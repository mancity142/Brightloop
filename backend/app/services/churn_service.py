"""Explainable churn risk scoring (Phase 64).

This is a *rule*, not a model. Every point comes from a committed row, every
score carries the factors that produced it, and the same inputs always produce
the same output. That is deliberate: a model cannot earn a place on this
platform until it beats this baseline on held-out data (DECISIONS-073).

Signals, all currency-free so scores compare across plans and currencies:

- **Scheduled cancellation** (55): a live subscription with
  ``cancel_at_period_end``. The clearest possible statement of intent.
- **Past-due age** (up to 25): 3 points per day for the oldest open invoice
  past its due date. A bill that is a day late is a nudge; a month late is a
  relationship problem.
- **Failed payments in 90 days** (up to 15): 5 points each. Repeated failures
  are a payment-method problem, not a pricing one.
- **Usage drop** (up to 25): the current 7-day total against the previous
  7-day total for the same metric. It only counts with a real baseline
  (at least 50 units across at least 3 events), because a customer who never
  reported usage has no drop - only missing data.

The total is capped at 100. Tiers: ``critical`` >= 70, ``at_risk`` >= 45,
``watch`` >= 20, otherwise ``low``. The suggested action names the highest
contributing factor, so an account owner gets one next step rather than a
generic "follow up".

Everything is read-only. ``snapshot`` is the only write, and it is idempotent
per UTC day unless explicitly forced.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models.churn import ChurnRiskSnapshot, ChurnTier
from app.models.churn_model import ChurnModelArtifact, ChurnPredictionLog
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.usage import UsageEvent
from app.models.user import User, UserRole
from app.services.churn_model import (
    active_artifact,
    feature_vector,
    predict_probability,
)

LIVE_STATUSES = (
    SubscriptionStatus.trialing,
    SubscriptionStatus.active,
    SubscriptionStatus.past_due,
    SubscriptionStatus.paused,
)

SCHEDULED_CANCELLATION_POINTS = 55
OVERDUE_POINTS_PER_DAY = 3
OVERDUE_MAX_POINTS = 25
FAILED_PAYMENT_POINTS = 5
FAILED_PAYMENT_MAX_POINTS = 15
FAILED_PAYMENT_WINDOW_DAYS = 90
USAGE_WINDOW_DAYS = 7
USAGE_MIN_PRIOR_QUANTITY = 50
USAGE_MIN_PRIOR_EVENTS = 3
USAGE_DROP_MAX_POINTS = 25
USAGE_DROP_MULTIPLIER = 30
MAX_SCORE = 100

TIER_CRITICAL = 70
TIER_AT_RISK = 45
TIER_WATCH = 20

_ACTION_BY_FACTOR = {
    "scheduled_cancellation": (
        "Confirm the cancellation date and ask for the reason; offer a pause "
        "or plan change before the period ends."
    ),
    "overdue_invoices": (
        "Send a payment reminder and confirm the payment method on file."
    ),
    "failed_payments": (
        "Ask the customer to update their payment method before the next renewal."
    ),
    "usage_drop": (
        "Check in about the usage drop and confirm the integration is still "
        "reporting."
    ),
}
_NO_ACTION = "No action needed; the account shows no churn signals."


@dataclass(frozen=True)
class ChurnSignal:
    """One contribution to a score, kept so the score is explainable."""

    code: str
    label: str
    points: int
    detail: str

    def as_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "label": self.label,
            "points": self.points,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ChurnRisk:
    customer_id: uuid.UUID
    customer_email: str
    score: int
    tier: ChurnTier
    factors: tuple[ChurnSignal, ...]
    action: str
    # Advisory model output, present only while a promoted artifact is active.
    model: dict[str, object] | None = None
    # Hidden serving input for prediction logging; never serialized.
    model_features: tuple[float, ...] | None = field(
        default=None, repr=False, compare=False
    )

    def as_dict(self) -> dict[str, object]:
        return {
            "customer_id": str(self.customer_id),
            "customer_email": self.customer_email,
            "score": self.score,
            "tier": self.tier.value,
            "factors": [factor.as_dict() for factor in self.factors],
            "action": self.action,
            "model": self.model,
        }


@dataclass(frozen=True)
class SnapshotResult:
    as_of: datetime
    written: int
    skipped: bool
    predictions_logged: int = 0


@dataclass(frozen=True)
class _BaseCustomer:
    customer_id: uuid.UUID
    email: str
    live_subscriptions: int
    scheduled_cancellations: int
    next_cancellation: datetime | None


def tier_for(score: int) -> ChurnTier:
    if score >= TIER_CRITICAL:
        return ChurnTier.critical
    if score >= TIER_AT_RISK:
        return ChurnTier.at_risk
    if score >= TIER_WATCH:
        return ChurnTier.watch
    return ChurnTier.low


def empty_tier_counts() -> dict[str, int]:
    return {tier.value: 0 for tier in ChurnTier}


class ChurnService:
    def __init__(self, session: Session, *, now: datetime | None = None) -> None:
        self._session = session
        self._now = now or utcnow()

    @property
    def as_of(self) -> datetime:
        return self._now

    # -- Scoring ----------------------------------------------------------

    def score_all(self) -> list[ChurnRisk]:
        """Score every active customer with at least one live subscription."""
        return self._compute(None)

    def risk_for_customer(self, customer_id: uuid.UUID) -> ChurnRisk | None:
        """Score one customer, or ``None`` when they have no live relationship."""
        user = self._session.get(User, customer_id)
        if user is None or user.role != UserRole.customer:
            return None
        risks = self._compute({customer_id})
        return risks[0] if risks else None

    def tier_counts(self, risks: Sequence[ChurnRisk] | None = None) -> dict[str, int]:
        counts = empty_tier_counts()
        for risk in self.score_all() if risks is None else risks:
            counts[risk.tier.value] += 1
        return counts

    def _compute(self, only: set[uuid.UUID] | None) -> list[ChurnRisk]:
        base = self._base_customers(only)
        if not base:
            return []
        ids = {customer.customer_id for customer in base}
        overdue = self._overdue(ids)
        failed = self._failed_payments(ids)
        usage = self._usage_windows(ids)
        risks = [
            self._score(
                customer,
                overdue=overdue.get(customer.customer_id, (0, None)),
                failed=failed.get(customer.customer_id, 0),
                usage=usage.get(customer.customer_id, ()),
            )
            for customer in base
        ]
        artifact = active_artifact(self._session)
        if artifact is not None:
            risks = [self._with_model(risk, artifact) for risk in risks]
        # Highest risk first, then a stable tie-break so API output and tests do
        # not depend on database row order.
        risks.sort(
            key=lambda risk: (
                -risk.score,
                risk.customer_email.lower(),
                str(risk.customer_id),
            )
        )
        return risks

    def _score(
        self,
        customer: _BaseCustomer,
        *,
        overdue: tuple[int, datetime | None],
        failed: int,
        usage: Iterable[tuple[str, int, int, int, int]],
    ) -> ChurnRisk:
        factors: list[ChurnSignal] = []

        if customer.scheduled_cancellations:
            detail = (
                f"{customer.scheduled_cancellations} live subscription(s) "
                "scheduled to cancel at period end"
            )
            if customer.next_cancellation is not None:
                detail += f" (next on {customer.next_cancellation.date().isoformat()})"
            factors.append(
                ChurnSignal(
                    code="scheduled_cancellation",
                    label="Scheduled cancellation",
                    points=SCHEDULED_CANCELLATION_POINTS,
                    detail=detail + ".",
                )
            )

        overdue_count, oldest_due = overdue
        if overdue_count and oldest_due is not None:
            days = max(1, (self._now - oldest_due).days)
            points = min(OVERDUE_MAX_POINTS, OVERDUE_POINTS_PER_DAY * days)
            factors.append(
                ChurnSignal(
                    code="overdue_invoices",
                    label="Past-due invoices",
                    points=points,
                    detail=(
                        f"{overdue_count} open invoice(s), oldest {days} day(s) "
                        "past due."
                    ),
                )
            )

        if failed:
            factors.append(
                ChurnSignal(
                    code="failed_payments",
                    label="Failed payments",
                    points=min(FAILED_PAYMENT_MAX_POINTS, FAILED_PAYMENT_POINTS * failed),
                    detail=(
                        f"{failed} failed payment attempt(s) in the last "
                        f"{FAILED_PAYMENT_WINDOW_DAYS} days."
                    ),
                )
            )

        drop = self._usage_drop_factor(usage)
        if drop is not None:
            factors.append(drop)

        score = min(MAX_SCORE, sum(factor.points for factor in factors))
        action = (
            _ACTION_BY_FACTOR[max(factors, key=lambda factor: factor.points).code]
            if factors
            else _NO_ACTION
        )
        return ChurnRisk(
            customer_id=customer.customer_id,
            customer_email=customer.email,
            score=score,
            tier=tier_for(score),
            factors=tuple(factors),
            action=action,
        )

    @staticmethod
    def _with_model(risk: ChurnRisk, artifact: ChurnModelArtifact) -> ChurnRisk:
        """Attach the active model's advisory probability to a rule score."""
        features = feature_vector(
            risk.score, [factor.as_dict() for factor in risk.factors]
        )
        return replace(
            risk,
            model={
                "version": artifact.version,
                "probability": predict_probability(artifact.artifact, features),
            },
            model_features=features,
        )

    def _usage_drop_factor(
        self, usage: Iterable[tuple[str, int, int, int, int]]
    ) -> ChurnSignal | None:
        """The single worst metric drop, if any metric has a real baseline."""
        best: ChurnSignal | None = None
        for metric_key, current_qty, current_events, prior_qty, prior_events in usage:
            if (
                prior_qty < USAGE_MIN_PRIOR_QUANTITY
                or prior_events < USAGE_MIN_PRIOR_EVENTS
                or current_qty >= prior_qty
            ):
                continue
            drop = (prior_qty - current_qty) / prior_qty
            points = min(USAGE_DROP_MAX_POINTS, round(drop * USAGE_DROP_MULTIPLIER))
            if points <= 0:
                continue
            signal = ChurnSignal(
                code="usage_drop",
                label="Usage drop",
                points=points,
                detail=(
                    f"{metric_key} fell {round(drop * 100)}% "
                    f"({prior_qty} -> {current_qty}) over "
                    f"{USAGE_WINDOW_DAYS} days; current window has "
                    f"{current_events} event(s)."
                ),
            )
            if best is None or signal.points > best.points:
                best = signal
        return best

    # -- Signal queries ---------------------------------------------------

    def _base_customers(
        self, only: set[uuid.UUID] | None
    ) -> list[_BaseCustomer]:
        statement = (
            select(
                Subscription.customer_id,
                User.email,
                func.count(Subscription.id),
                func.coalesce(
                    func.sum(
                        case(
                            (Subscription.cancel_at_period_end.is_(True), 1),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.min(
                    case(
                        (
                            Subscription.cancel_at_period_end.is_(True),
                            Subscription.current_period_end,
                        ),
                        else_=None,
                    )
                ),
            )
            .join(User, User.id == Subscription.customer_id)
            .where(
                Subscription.status.in_(LIVE_STATUSES),
                User.role == UserRole.customer,
                User.is_active.is_(True),
            )
            .group_by(Subscription.customer_id, User.email)
        )
        if only is not None:
            statement = statement.where(Subscription.customer_id.in_(only))
        rows = self._session.execute(statement).all()
        return [
            _BaseCustomer(
                customer_id=customer_id,
                email=email,
                live_subscriptions=int(live),
                scheduled_cancellations=int(scheduled or 0),
                next_cancellation=next_cancellation,
            )
            for customer_id, email, live, scheduled, next_cancellation in rows
        ]

    def _overdue(
        self, ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, tuple[int, datetime | None]]:
        rows = self._session.execute(
            select(
                Invoice.customer_id,
                func.count(Invoice.id),
                func.min(Invoice.due_date),
            )
            .where(
                Invoice.customer_id.in_(ids),
                Invoice.status == InvoiceStatus.open,
                Invoice.due_date < self._now,
            )
            .group_by(Invoice.customer_id)
        ).all()
        return {
            customer_id: (int(count), oldest_due)
            for customer_id, count, oldest_due in rows
        }

    def _failed_payments(self, ids: set[uuid.UUID]) -> dict[uuid.UUID, int]:
        since = self._now - timedelta(days=FAILED_PAYMENT_WINDOW_DAYS)
        rows = self._session.execute(
            select(Payment.customer_id, func.count(Payment.id))
            .where(
                Payment.customer_id.in_(ids),
                Payment.status == PaymentStatus.failed,
                Payment.created_at >= since,
                Payment.created_at <= self._now,
            )
            .group_by(Payment.customer_id)
        ).all()
        return {customer_id: int(count) for customer_id, count in rows}

    def _usage_windows(
        self, ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, list[tuple[str, int, int, int, int]]]:
        """Per customer and metric: (current qty/events, prior qty/events)."""
        current_start = self._now - timedelta(days=USAGE_WINDOW_DAYS)
        prior_start = current_start - timedelta(days=USAGE_WINDOW_DAYS)
        current = UsageEvent.occurred_at >= current_start
        prior = and_(
            UsageEvent.occurred_at >= prior_start,
            UsageEvent.occurred_at < current_start,
        )
        rows = self._session.execute(
            select(
                UsageEvent.customer_id,
                UsageEvent.metric_key,
                func.coalesce(
                    func.sum(UsageEvent.quantity).filter(current), 0
                ),
                func.coalesce(func.count(UsageEvent.id).filter(current), 0),
                func.coalesce(func.sum(UsageEvent.quantity).filter(prior), 0),
                func.coalesce(func.count(UsageEvent.id).filter(prior), 0),
            )
            .where(
                UsageEvent.customer_id.in_(ids),
                UsageEvent.occurred_at >= prior_start,
                UsageEvent.occurred_at < self._now,
            )
            .group_by(UsageEvent.customer_id, UsageEvent.metric_key)
        ).all()
        grouped: dict[uuid.UUID, list[tuple[str, int, int, int, int]]] = {}
        for customer_id, metric_key, cur_qty, cur_events, prev_qty, prev_events in rows:
            grouped.setdefault(customer_id, []).append(
                (
                    metric_key,
                    int(cur_qty or 0),
                    int(cur_events or 0),
                    int(prev_qty or 0),
                    int(prev_events or 0),
                )
            )
        return grouped

    # -- Persistence ------------------------------------------------------

    def snapshot(self, *, force: bool = False) -> SnapshotResult:
        """Write today's scores once; ``force`` refreshes an existing day.

        The early existence check keeps the worker cheap: it calls this every
        cycle, and only the first cycle of a UTC day does the full scan.
        """
        today = self._now.astimezone(UTC).date()
        if not force and self._has_snapshot(today):
            return SnapshotResult(as_of=self._now, written=0, skipped=True)

        risks = self.score_all()
        if not risks:
            return SnapshotResult(as_of=self._now, written=0, skipped=False)

        rows = [
            {
                "customer_id": risk.customer_id,
                "snapshot_date": today,
                "score": risk.score,
                "tier": risk.tier,
                "factors": [factor.as_dict() for factor in risk.factors],
                "action": risk.action,
            }
            for risk in risks
        ]
        insert = pg_insert(ChurnRiskSnapshot).values(rows)
        if force:
            statement = insert.on_conflict_do_update(
                constraint="uq_churn_risk_customer_day",
                set_={
                    "score": insert.excluded.score,
                    "tier": insert.excluded.tier,
                    "factors": insert.excluded.factors,
                    "action": insert.excluded.action,
                    "created_at": func.now(),
                },
            )
        else:
            statement = insert.on_conflict_do_nothing(
                constraint="uq_churn_risk_customer_day"
            )
        written = len(
            list(
                self._session.execute(
                    statement.returning(ChurnRiskSnapshot.id)
                ).scalars()
            )
        )
        predictions_logged = self._log_predictions(risks, today)
        return SnapshotResult(
            as_of=self._now,
            written=written,
            skipped=False,
            predictions_logged=predictions_logged,
        )

    def _log_predictions(self, risks: list[ChurnRisk], today: date) -> int:
        """Persist today's model predictions beside the rule snapshots.

        Logged by the same daily job that writes snapshots, never on a GET:
        reads stay side-effect free. The unique constraint makes a retry a
        no-op. Returns 0 when no artifact is active.
        """
        artifact = active_artifact(self._session)
        if artifact is None:
            return 0
        rows: list[dict[str, object]] = []
        for risk in risks:
            if (
                risk.model is None
                or risk.model.get("version") != artifact.version
                or risk.model_features is None
            ):
                continue
            probability = risk.model.get("probability")
            if not isinstance(probability, (int, float)):
                continue
            rows.append(
                {
                    "customer_id": risk.customer_id,
                    "model_id": artifact.id,
                    "model_version": artifact.version,
                    "snapshot_date": today,
                    "rule_score": risk.score,
                    "probability": float(probability),
                    "features": list(risk.model_features),
                }
            )
        if not rows:
            return 0
        logged = len(
            list(
                self._session.execute(
                    pg_insert(ChurnPredictionLog)
                    .values(rows)
                    .on_conflict_do_nothing(
                        constraint="uq_churn_prediction_customer_day_model"
                    )
                    .returning(ChurnPredictionLog.id)
                ).scalars()
            )
        )
        return logged

    def _has_snapshot(self, day: date) -> bool:
        return (
            self._session.scalar(
                select(func.count())
                .select_from(ChurnRiskSnapshot)
                .where(ChurnRiskSnapshot.snapshot_date == day)
            )
            or 0
        ) > 0

    def history(
        self, customer_id: uuid.UUID, *, limit: int = 30
    ) -> list[ChurnRiskSnapshot]:
        return list(
            self._session.scalars(
                select(ChurnRiskSnapshot)
                .where(ChurnRiskSnapshot.customer_id == customer_id)
                .order_by(ChurnRiskSnapshot.snapshot_date.desc())
                .limit(limit)
            ).all()
        )

    def latest_tier_counts(self) -> dict[str, int]:
        """Counts from the most recent snapshot day, for the metrics gauge."""
        counts = empty_tier_counts()
        latest = select(func.max(ChurnRiskSnapshot.snapshot_date)).scalar_subquery()
        rows = self._session.execute(
            select(ChurnRiskSnapshot.tier, func.count(ChurnRiskSnapshot.id))
            .where(ChurnRiskSnapshot.snapshot_date == latest)
            .group_by(ChurnRiskSnapshot.tier)
        ).all()
        for tier, count in rows:
            key = getattr(tier, "value", tier)
            counts[str(key)] = int(count)
        return counts


def snapshot_as_dict(snapshot: ChurnRiskSnapshot) -> dict[str, Any]:
    """API/copilot shape for a stored snapshot."""
    return {
        "customer_id": str(snapshot.customer_id),
        "snapshot_date": snapshot.snapshot_date.isoformat(),
        "score": snapshot.score,
        "tier": snapshot.tier.value,
        "factors": snapshot.factors,
        "action": snapshot.action,
    }
