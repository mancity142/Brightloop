"""Cohort MRR and dunning-survival forecast (Phase 62).

This is a *mechanical* forecast, not a model: every horizon is current MRR
minus cancellations that are already scheduled, plus the share of overdue
cash that the ladder has historically recovered at the same step. Nothing is
extrapolated, and no growth trend is invented from a handful of months.

Horizons are 30/60/90 days. A scheduled cancellation
(``cancel_at_period_end``) leaves MRR at the end of its paid period, so it
reduces the projection for every horizon at or beyond that date. Empirical
dunning recovery is computed per attempt number: attempts followed by a paid
invoice within 30 days are recoveries, and the same rate is applied to the
remaining balance of invoices currently past due.

The service is read-only and aggregate-only.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models.catalog import Plan
from app.models.dunning import DunningAttempt
from app.models.invoices import Invoice, InvoiceStatus
from app.models.plan_changes import SubscriptionPlanChange
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.services.analytics_service import _monthly_expr

HORIZONS = (30, 60, 90)
RECOVERY_WINDOW_DAYS = 30
PLAN_CHANGE_LOOKBACK_DAYS = 90
PLAN_CHANGE_MIN_EVENTS = 10
PLAN_CHANGE_MIN_COVERAGE_DAYS = 90
BILLABLE_STATUSES = (SubscriptionStatus.active, SubscriptionStatus.past_due)


class ForecastService:
    def __init__(self, session: Session, *, now: datetime | None = None) -> None:
        self._session = session
        self._now = now or utcnow()

    def forecast(self) -> dict[str, Any]:
        current_mrr, scheduled, billable_count, scheduled_count = (
            self._mrr_and_scheduled()
        )

        rates = self._recovery_rates()
        recoverable = self._recoverable_exposure(rates)
        plan_changes = self._plan_change_activity()

        horizons: list[dict[str, Any]] = []
        for days in HORIZONS:
            cutoff = self._now + timedelta(days=days)
            drops: dict[str, int] = {}
            for currency, end, monthly in scheduled:
                if end <= cutoff:
                    drops[currency] = drops.get(currency, 0) + monthly
            projected = {
                currency: amount - drops.get(currency, 0)
                for currency, amount in current_mrr.items()
            }
            horizons.append(
                {
                    "days": days,
                    "projected_mrr_by_currency": _amounts(projected),
                    "scheduled_drops_by_currency": _amounts(drops),
                    "expected_recovery_by_currency": _amounts(recoverable),
                    "run_rate_scenario_by_currency": (
                        self._run_rate_scenario(
                            projected,
                            plan_changes,
                            horizon_days=days,
                        )
                    ),
                }
            )

        return {
            "as_of": self._now.isoformat(),
            "horizons": horizons,
            "current_mrr_by_currency": _amounts(current_mrr),
            "dunning_recovery_rates": rates,
            "plan_change_activity": plan_changes,
            "basis": {
                "billable_subscriptions": billable_count,
                "scheduled_cancellations": scheduled_count,
                "past_due_invoices": self._past_due_count(),
                "recovery_window_days": RECOVERY_WINDOW_DAYS,
                "plan_change_history": {
                    "lookback_days": PLAN_CHANGE_LOOKBACK_DAYS,
                    "changes_in_window": plan_changes["changes_in_window"],
                    "run_rate_available": plan_changes["run_rate"]["available"],
                },
                "method": (
                    "Mechanical: current MRR minus scheduled cancellations; "
                    "dunning recovery is the historical paid-after-attempt rate, "
                    "applied to today's overdue balances. No trend is extrapolated "
                    "into the base projection. The optional run-rate scenario "
                    "repeats the observed net plan-change delta, and is absent "
                    "until the history is long and large enough."
                ),
            },
        }

    def _run_rate_scenario(
        self,
        projected: dict[str, int],
        activity: dict[str, Any],
        *,
        horizon_days: int,
    ) -> list[dict[str, object]] | None:
        """Repeat the observed net plan-change delta; never invent one.

        This is a separate scenario, not the base projection. It is absent
        until there are at least 90 days of history and 10 changes, because a
        run-rate fitted to a handful of events is noise dressed as a forecast.
        A negative run-rate can never make MRR negative.
        """
        run_rate = activity["run_rate"]
        if not run_rate["available"]:
            return None
        # Use the unrounded 90-day net so rounding the displayed monthly
        # figure does not accumulate drift across horizons.
        net = {
            row["currency"]: int(row["amount_minor"])
            for row in activity["windows"][-1]["net_mrr_delta_by_currency"]
        }
        scenario: dict[str, int] = {}
        for currency, amount in projected.items():
            delta = round(
                net.get(currency, 0)
                * horizon_days
                / PLAN_CHANGE_LOOKBACK_DAYS
            )
            scenario[currency] = max(0, amount + delta)
        return _amounts(scenario)

    # -- inputs ------------------------------------------------------------

    def _mrr_and_scheduled(
        self,
    ) -> tuple[dict[str, int], list[tuple[str, datetime, int]], int, int]:
        """Current MRR and scheduled cancellations, aggregated in SQL.

        The old implementation loaded every billable subscription into Python
        and summed it there. On a 10k-subscription book that was the largest
        cost in the forecast; the database now returns one row per currency
        (and one per currency/period for scheduled cancellations).
        """
        monthly = _monthly_expr(
            Subscription.unit_amount_minor * Subscription.quantity
        )
        mrr_rows = self._session.execute(
            select(
                Subscription.currency,
                func.count(),
                func.sum(monthly),
            )
            .join(Plan, Subscription.plan_id == Plan.id)
            .where(Subscription.status.in_(BILLABLE_STATUSES))
            .group_by(Subscription.currency)
        ).all()
        current_mrr = {
            currency: int(amount or 0) for currency, _count, amount in mrr_rows
        }
        billable_count = sum(int(count) for _currency, count, _amount in mrr_rows)

        scheduled_rows = self._session.execute(
            select(
                Subscription.currency,
                Subscription.current_period_end,
                func.count(),
                func.sum(monthly),
            )
            .join(Plan, Subscription.plan_id == Plan.id)
            .where(
                Subscription.status.in_(BILLABLE_STATUSES),
                Subscription.cancel_at_period_end.is_(True),
                Subscription.current_period_end.is_not(None),
                Subscription.current_period_end > self._now,
            )
            .group_by(Subscription.currency, Subscription.current_period_end)
        ).all()
        scheduled: list[tuple[str, datetime, int]] = []
        scheduled_count = 0
        for currency, end, count, amount in scheduled_rows:
            scheduled_count += int(count)
            if end is not None:
                scheduled.append((currency, end, int(amount or 0)))
        return current_mrr, scheduled, billable_count, scheduled_count

    def _plan_change_activity(self) -> dict[str, Any]:
        """Recent upgrades/downgrades and a gated run-rate.

        The base forecast never extrapolates. This block exposes what actually
        changed and offers a clearly-labelled run-rate scenario only once the
        history is long enough to be worth reading.
        """
        first = self._session.scalar(
            select(func.min(SubscriptionPlanChange.created_at))
        )
        since = self._now - timedelta(days=PLAN_CHANGE_LOOKBACK_DAYS)
        rows = self._session.execute(
            select(
                SubscriptionPlanChange.currency,
                SubscriptionPlanChange.mrr_delta_minor,
                SubscriptionPlanChange.change_kind,
                SubscriptionPlanChange.created_at,
            )
            .where(
                SubscriptionPlanChange.created_at >= since,
                SubscriptionPlanChange.created_at <= self._now,
            )
            .order_by(SubscriptionPlanChange.created_at)
        ).all()
        coverage_days = (
            max(0, int((self._now - first).total_seconds() // 86400))
            if first is not None
            else 0
        )
        total = len(rows)
        reason: str | None = None
        if coverage_days < PLAN_CHANGE_MIN_COVERAGE_DAYS:
            reason = (
                f"Only {coverage_days} day(s) of plan-change history; "
                f"need {PLAN_CHANGE_MIN_COVERAGE_DAYS}."
            )
        elif total < PLAN_CHANGE_MIN_EVENTS:
            reason = (
                f"Only {total} plan change(s) in the last "
                f"{PLAN_CHANGE_LOOKBACK_DAYS} days; need "
                f"{PLAN_CHANGE_MIN_EVENTS}."
            )
        available = reason is None

        monthly: list[dict[str, object]] = []
        if available:
            net: dict[str, int] = {}
            for currency, delta, _kind, _created in rows:
                net[currency] = net.get(currency, 0) + int(delta)
            monthly = _amounts(
                {
                    currency: round(
                        amount * 30 / PLAN_CHANGE_LOOKBACK_DAYS
                    )
                    for currency, amount in net.items()
                }
            )

        return {
            "first_change_at": first.isoformat() if first is not None else None,
            "coverage_days": coverage_days,
            "lookback_days": PLAN_CHANGE_LOOKBACK_DAYS,
            "changes_in_window": total,
            "windows": [
                self._plan_change_window(rows, days=30),
                self._plan_change_window(rows, days=90),
            ],
            "run_rate": {
                "available": available,
                "reason": reason,
                "observed_days": min(
                    PLAN_CHANGE_LOOKBACK_DAYS, coverage_days
                ),
                "monthly_net_delta_by_currency": monthly,
                "assumption": (
                    "Repeats the net plan-change delta observed over the last "
                    f"{PLAN_CHANGE_LOOKBACK_DAYS} days once per month. It is a "
                    "scenario, not a prediction and not part of the base "
                    "projection."
                ),
            },
        }

    def _plan_change_window(
        self, rows: Sequence[Any], *, days: int
    ) -> dict[str, Any]:
        cutoff = self._now - timedelta(days=days)
        selected = [row for row in rows if row.created_at >= cutoff]
        counts = {"upgrade": 0, "downgrade": 0, "lateral": 0}
        net: dict[str, int] = {}
        for currency, delta, kind, _created in selected:
            key = getattr(kind, "value", str(kind))
            if key in counts:
                counts[key] += 1
            net[currency] = net.get(currency, 0) + int(delta)
        return {
            "days": days,
            "upgrades": counts["upgrade"],
            "downgrades": counts["downgrade"],
            "lateral": counts["lateral"],
            "net_mrr_delta_by_currency": _amounts(net),
        }

    def _recovery_rates(self) -> dict[str, float]:
        """Per dunning step: share of attempts followed by payment in 30 days.

        Aggregated in SQL: only one row per attempt step crosses the wire,
        instead of every attempt in the history.
        """
        recovered_condition = and_(
            Invoice.paid_at.is_not(None),
            Invoice.paid_at >= DunningAttempt.created_at,
            Invoice.paid_at
            <= DunningAttempt.created_at
            + timedelta(days=RECOVERY_WINDOW_DAYS),
        )
        rows = self._session.execute(
            select(
                DunningAttempt.attempt_number,
                func.count(),
                func.count().filter(recovered_condition),
            )
            .join(Invoice, Invoice.id == DunningAttempt.invoice_id)
            .group_by(DunningAttempt.attempt_number)
        ).all()
        return {
            str(step): round(int(recovered) / int(total), 4)
            for step, total, recovered in rows
            if int(total) > 0
        }

    def _recoverable_exposure(self, rates: dict[str, float]) -> dict[str, int]:
        """Expected dunning recovery, grouped in SQL by currency and step.

        Only one row per (currency, latest step) is returned; the historical
        rate is applied in Python with integer truncation, not by loading
        every open invoice.
        """
        latest_steps = (
            select(
                DunningAttempt.invoice_id,
                func.max(DunningAttempt.attempt_number).label("step"),
            )
            .group_by(DunningAttempt.invoice_id)
            .subquery()
        )
        rows = self._session.execute(
            select(
                Invoice.currency,
                latest_steps.c.step,
                func.sum(Invoice.total_minor - Invoice.amount_paid_minor),
            )
            .join(latest_steps, latest_steps.c.invoice_id == Invoice.id)
            .where(
                Invoice.status == InvoiceStatus.open,
                Invoice.due_date < self._now,
                Invoice.total_minor > Invoice.amount_paid_minor,
            )
            .group_by(Invoice.currency, latest_steps.c.step)
        ).all()
        expected: dict[str, int] = {}
        for currency, step, remaining in rows:
            rate = rates.get(str(step), 0.0)
            if rate <= 0:
                continue
            expected[currency] = expected.get(currency, 0) + int(
                int(remaining or 0) * rate
            )
        return expected

    def _past_due_count(self) -> int:
        return int(
            self._session.scalar(
                select(func.count())
                .select_from(Invoice)
                .where(
                    Invoice.status == InvoiceStatus.open,
                    Invoice.due_date < self._now,
                )
            )
            or 0
        )


def _amounts(values: dict[str, int]) -> list[dict[str, object]]:
    return [
        {"currency": currency, "amount_minor": amount}
        for currency, amount in sorted(values.items())
    ]
