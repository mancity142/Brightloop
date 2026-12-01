"""Usage ingestion and read-time aggregation (Phase 63).

The service is deliberately small: it validates, authorizes, and writes raw
facts. It never aggregates on write, never prices anything, and never commits -
the request middleware owns the transaction, exactly like every other service.

Two rules keep the table trustworthy:

- **Idempotent batches.** Each sample may carry an ``idempotency_key``; the
  unique constraint on ``(subscription_id, metric_key, idempotency_key)`` turns
  a replayed batch into zero new rows. The result reports how many rows were
  actually accepted, so a client can tell a retry from a fresh ingest.
- **Bounded honesty.** Timestamps must be timezone-aware and not in the future
  (a small clock-skew allowance), quantities must be positive, and metric keys
  must be stable lowercase identifiers. Everything else is rejected with a
  structured error rather than coerced.

Aggregation is a read: ``summarize`` returns per-metric totals for one
subscription and ``daily`` returns the per-day series a trend check needs.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.errors import NotFoundError, PermissionDeniedError, UnprocessableError
from app.models.subscriptions import Subscription
from app.models.usage import UsageEvent
from app.models.user import User, UserRole

# Stable lowercase identifiers: ``api.calls``, ``storage.gb_hours``,
# ``events:processed``. Deliberately narrow so a metric cannot arrive as
# ``API Calls (v2)`` in one integration and ``api_calls`` in another.
METRIC_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,99}$")

# A batch larger than this is a bulk import, which deserves its own operator
# script and progress reporting rather than an HTTP request.
MAX_BATCH_SIZE = 500

# Clients may be a few minutes ahead; anything further is a clock bug that
# would corrupt a usage-drop window, not a measurement.
FUTURE_SKEW = timedelta(minutes=5)


@dataclass(frozen=True)
class UsageSample:
    """One reported measurement, before it is persisted."""

    metric_key: str
    quantity: int
    occurred_at: datetime
    idempotency_key: str | None = None


@dataclass(frozen=True)
class IngestResult:
    accepted: int
    duplicates: int


@dataclass(frozen=True)
class MetricSummary:
    metric_key: str
    quantity: int
    events: int
    first_occurred_at: datetime | None
    last_occurred_at: datetime | None


@dataclass(frozen=True)
class DailyUsage:
    day: date
    quantity: int
    events: int


def normalize_metric_key(raw: str) -> str:
    """Lowercase and validate a metric key, or reject it with the reason."""
    key = raw.strip().lower()
    if not METRIC_KEY_PATTERN.match(key):
        raise UnprocessableError(
            "Invalid usage metric key.",
            details={
                "metric_key": raw,
                "expected": (
                    "lowercase letters, digits, '.', ':', '_' or '-', "
                    "starting with a letter or digit, at most 100 characters"
                ),
            },
        )
    return key


def _validate_sample(sample: UsageSample, *, now: datetime, index: int) -> UsageSample:
    if sample.quantity <= 0:
        raise UnprocessableError(
            "Usage quantity must be positive.",
            details={"index": index, "quantity": sample.quantity},
        )
    if sample.occurred_at.tzinfo is None:
        raise UnprocessableError(
            "Usage timestamp must include a timezone offset.",
            details={"index": index},
        )
    occurred = sample.occurred_at.astimezone(UTC)
    if occurred > now + FUTURE_SKEW:
        raise UnprocessableError(
            "Usage timestamp is in the future.",
            details={"index": index, "occurred_at": occurred.isoformat()},
        )
    key = normalize_metric_key(sample.metric_key)
    dedupe = sample.idempotency_key.strip() if sample.idempotency_key else None
    return UsageSample(
        metric_key=key,
        quantity=sample.quantity,
        occurred_at=occurred,
        idempotency_key=dedupe or None,
    )


class UsageService:
    def __init__(self, session: Session) -> None:
        self._session = session

    # -- Lookup -----------------------------------------------------------

    def _subscription(self, subscription_id: uuid.UUID, *, actor: User) -> Subscription:
        subscription = self._session.get(Subscription, subscription_id)
        if subscription is None:
            raise NotFoundError("Subscription not found.")
        if actor.role == UserRole.customer and subscription.customer_id != actor.id:
            raise PermissionDeniedError("This subscription belongs to another customer.")
        return subscription

    # -- Writes -----------------------------------------------------------

    def record(
        self,
        subscription_id: uuid.UUID,
        samples: Sequence[UsageSample],
        *,
        actor: User,
        source: str = "api",
        now: datetime | None = None,
    ) -> IngestResult:
        """Insert a batch of measurements; replays are no-ops, not errors.

        Usage is recorded for any subscription state - a customer can report
        consumption up to the moment service ends - and billing (Phase 66)
        decides whether it is chargeable. Keeping the fact is the honest
        default; discarding it because the status moved on is not.
        """
        subscription = self._subscription(subscription_id, actor=actor)
        if not samples:
            raise UnprocessableError("At least one usage sample is required.")
        if len(samples) > MAX_BATCH_SIZE:
            raise UnprocessableError(
                "Usage batch is too large.",
                details={"size": len(samples), "max": MAX_BATCH_SIZE},
            )

        horizon = now or utcnow()
        checked = [
            _validate_sample(sample, now=horizon, index=index)
            for index, sample in enumerate(samples)
        ]

        rows = [
            {
                "subscription_id": subscription.id,
                "customer_id": subscription.customer_id,
                "metric_key": sample.metric_key,
                "quantity": sample.quantity,
                "occurred_at": sample.occurred_at,
                "idempotency_key": sample.idempotency_key,
                "source": source,
            }
            for sample in checked
        ]
        statement = (
            pg_insert(UsageEvent)
            .values(rows)
            .on_conflict_do_nothing(constraint="uq_usage_events_idempotency")
            .returning(UsageEvent.id)
        )
        accepted = len(list(self._session.execute(statement).scalars()))
        return IngestResult(accepted=accepted, duplicates=len(rows) - accepted)

    # -- Reads ------------------------------------------------------------

    def summarize(
        self,
        subscription_id: uuid.UUID,
        *,
        actor: User,
        metric_key: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[MetricSummary]:
        """Per-metric totals for one subscription over ``[since, until]``."""
        subscription = self._subscription(subscription_id, actor=actor)
        conditions: list[ColumnElement[bool]] = [
            UsageEvent.subscription_id == subscription.id
        ]
        if metric_key is not None:
            conditions.append(UsageEvent.metric_key == normalize_metric_key(metric_key))
        if since is not None:
            conditions.append(UsageEvent.occurred_at >= _as_utc(since, "since"))
        if until is not None:
            conditions.append(UsageEvent.occurred_at <= _as_utc(until, "until"))

        rows = self._session.execute(
            select(
                UsageEvent.metric_key,
                func.sum(UsageEvent.quantity),
                func.count(UsageEvent.id),
                func.min(UsageEvent.occurred_at),
                func.max(UsageEvent.occurred_at),
            )
            .where(*conditions)
            .group_by(UsageEvent.metric_key)
            .order_by(UsageEvent.metric_key)
        ).all()
        return [
            MetricSummary(
                metric_key=key,
                quantity=int(total or 0),
                events=int(events or 0),
                first_occurred_at=first,
                last_occurred_at=last,
            )
            for key, total, events, first, last in rows
        ]

    def daily(
        self,
        subscription_id: uuid.UUID,
        metric_key: str,
        *,
        actor: User,
        since: datetime,
        until: datetime,
    ) -> list[DailyUsage]:
        """The per-UTC-day series for one metric, days with data only.

        Days with no usage are absent rather than zero-filled: the caller
        decides how to treat a gap, and inventing zeros would turn a missing
        integration into a usage-drop signal.
        """
        subscription = self._subscription(subscription_id, actor=actor)
        if _as_utc(since, "since") > _as_utc(until, "until"):
            raise UnprocessableError("The usage window starts after it ends.")
        key = normalize_metric_key(metric_key)
        # Convert to a timestamp *without* time zone in UTC before truncating,
        # so the day boundary is UTC regardless of the session TimeZone.
        utc_day = func.date_trunc(
            "day", func.timezone("UTC", UsageEvent.occurred_at)
        ).label("day")
        rows = self._session.execute(
            select(
                utc_day,
                func.sum(UsageEvent.quantity),
                func.count(UsageEvent.id),
            )
            .where(
                UsageEvent.subscription_id == subscription.id,
                UsageEvent.metric_key == key,
                UsageEvent.occurred_at >= since,
                UsageEvent.occurred_at <= until,
            )
            .group_by(utc_day)
            .order_by(utc_day)
        ).all()
        return [
            DailyUsage(
                day=day.date() if isinstance(day, datetime) else day,
                quantity=int(total or 0),
                events=int(events or 0),
            )
            for day, total, events in rows
        ]


def _as_utc(value: datetime, field: str) -> datetime:
    if value.tzinfo is None:
        raise UnprocessableError(
            "Usage window boundaries must include a timezone offset.",
            details={"field": field},
        )
    return value.astimezone(UTC)
