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

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models.catalog import IntervalUnit, Plan
from app.models.dunning import DunningAttempt
from app.models.invoices import Invoice, InvoiceStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.services.analytics_service import normalize_to_month

HORIZONS = (30, 60, 90)
RECOVERY_WINDOW_DAYS = 30
BILLABLE_STATUSES = (SubscriptionStatus.active, SubscriptionStatus.past_due)


@dataclass(frozen=True)
class BillableSubscription:
    currency: str
    interval_unit: IntervalUnit
    unit_amount_minor: int
    quantity: int
    cancel_at_period_end: bool
    current_period_end: datetime | None

    @property
    def monthly_minor(self) -> int:
        return normalize_to_month(
            self.unit_amount_minor * self.quantity, self.interval_unit.value
        )


class ForecastService:
    def __init__(self, session: Session, *, now: datetime | None = None) -> None:
        self._session = session
        self._now = now or utcnow()

    def forecast(self) -> dict[str, Any]:
        subscriptions = self._billable_subscriptions()
        current_mrr: dict[str, int] = {}
        scheduled: list[tuple[str, datetime, int]] = []
        for subscription in subscriptions:
            current_mrr[subscription.currency] = (
                current_mrr.get(subscription.currency, 0)
                + subscription.monthly_minor
            )
            end = subscription.current_period_end
            if subscription.cancel_at_period_end and end is not None and end > self._now:
                scheduled.append((subscription.currency, end, subscription.monthly_minor))

        rates = self._recovery_rates()
        recoverable = self._recoverable_exposure(rates)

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
                }
            )

        return {
            "as_of": self._now.isoformat(),
            "horizons": horizons,
            "current_mrr_by_currency": _amounts(current_mrr),
            "dunning_recovery_rates": rates,
            "basis": {
                "billable_subscriptions": len(subscriptions),
                "scheduled_cancellations": len(scheduled),
                "past_due_invoices": self._past_due_count(),
                "recovery_window_days": RECOVERY_WINDOW_DAYS,
                "method": (
                    "Mechanical: current MRR minus scheduled cancellations; "
                    "dunning recovery is the historical paid-after-attempt rate, "
                    "applied to today's overdue balances. No trend is extrapolated."
                ),
            },
        }

    # -- inputs ------------------------------------------------------------

    def _billable_subscriptions(self) -> list[BillableSubscription]:
        rows = self._session.execute(
            select(
                Subscription.currency,
                Plan.interval_unit,
                Subscription.unit_amount_minor,
                Subscription.quantity,
                Subscription.cancel_at_period_end,
                Subscription.current_period_end,
            )
            .join(Plan, Subscription.plan_id == Plan.id)
            .where(Subscription.status.in_(BILLABLE_STATUSES))
        ).all()
        return [
            BillableSubscription(
                currency=currency,
                interval_unit=unit,
                unit_amount_minor=amount,
                quantity=quantity,
                cancel_at_period_end=cancel,
                current_period_end=end,
            )
            for currency, unit, amount, quantity, cancel, end in rows
        ]

    def _recovery_rates(self) -> dict[str, float]:
        """Per dunning step: share of attempts followed by payment in 30 days."""
        rows = self._session.execute(
            select(
                DunningAttempt.attempt_number,
                DunningAttempt.created_at,
                Invoice.paid_at,
            ).join(Invoice, Invoice.id == DunningAttempt.invoice_id)
        ).all()
        totals: dict[int, int] = {}
        recovered: dict[int, int] = {}
        for attempt_number, created_at, paid_at in rows:
            totals[attempt_number] = totals.get(attempt_number, 0) + 1
            created = cast(datetime, created_at) if created_at is not None else None
            if (
                paid_at is not None
                and created is not None
                and paid_at >= created
                and paid_at <= created + timedelta(days=RECOVERY_WINDOW_DAYS)
            ):
                recovered[attempt_number] = recovered.get(attempt_number, 0) + 1
        return {
            str(step): round(recovered.get(step, 0) / total, 4)
            for step, total in sorted(totals.items())
        }

    def _latest_attempt_steps(self) -> dict[str, int]:
        rows = self._session.execute(
            select(DunningAttempt.invoice_id, func.max(DunningAttempt.attempt_number))
            .group_by(DunningAttempt.invoice_id)
        ).all()
        return {str(invoice_id): int(step) for invoice_id, step in rows}

    def _recoverable_exposure(self, rates: dict[str, float]) -> dict[str, int]:
        latest = self._latest_attempt_steps()
        rows = self._session.execute(
            select(
                Invoice.id,
                Invoice.currency,
                Invoice.total_minor,
                Invoice.amount_paid_minor,
            ).where(
                Invoice.status == InvoiceStatus.open,
                Invoice.due_date < self._now,
            )
        ).all()
        expected: dict[str, int] = {}
        for invoice_id, currency, total, paid in rows:
            remaining = max(0, int(total) - int(paid))
            if remaining == 0:
                continue
            step = latest.get(str(invoice_id))
            rate = rates.get(str(step), 0.0) if step is not None else 0.0
            if rate <= 0:
                continue
            expected[currency] = expected.get(currency, 0) + int(remaining * rate)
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
