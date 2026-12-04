"""Usage metering routes (Phase 63).

Ingestion and reads are open to any authenticated user; the service enforces
that a customer only touches their own subscription, while staff and admins
may report or read for any subscription (metered usage often arrives from a
staff-run import). There is deliberately no unauthenticated ingestion surface:
a public endpoint would need its own API-key scheme, which does not exist yet.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.db import get_db
from app.models.user import User
from app.schemas.usage import (
    UsageBatchIn,
    UsageDailyOut,
    UsageDayOut,
    UsageEstimateLineOut,
    UsageEstimateOut,
    UsageIngestOut,
    UsageMetricOut,
    UsageSummaryOut,
)
from app.services.usage_billing import estimate_current_period
from app.services.usage_service import UsageSample, UsageService

router = APIRouter(prefix="/subscriptions", tags=["usage"])


@router.post("/{subscription_id}/usage", response_model=UsageIngestOut)
def report_usage(
    subscription_id: uuid.UUID,
    payload: UsageBatchIn,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> UsageIngestOut:
    """Record a batch of measurements; a replay is a no-op, not an error."""
    result = UsageService(session).record(
        subscription_id,
        [
            UsageSample(
                metric_key=sample.metric_key,
                quantity=sample.quantity,
                occurred_at=sample.occurred_at,
                idempotency_key=sample.idempotency_key,
            )
            for sample in payload.samples
        ],
        actor=actor,
    )
    return UsageIngestOut(accepted=result.accepted, duplicates=result.duplicates)


@router.get("/{subscription_id}/usage", response_model=UsageSummaryOut)
def read_usage_summary(
    subscription_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    metric_key: str | None = None,
    since: AwareDatetime | None = None,
    until: AwareDatetime | None = None,
) -> UsageSummaryOut:
    """Per-metric totals for one subscription, optionally narrowed."""
    rows = UsageService(session).summarize(
        subscription_id,
        actor=actor,
        metric_key=metric_key,
        since=since,
        until=until,
    )
    return UsageSummaryOut(
        subscription_id=subscription_id,
        since=since,
        until=until,
        metrics=[
            UsageMetricOut(
                metric_key=row.metric_key,
                quantity=row.quantity,
                events=row.events,
                first_occurred_at=row.first_occurred_at,
                last_occurred_at=row.last_occurred_at,
            )
            for row in rows
        ],
    )


@router.get("/{subscription_id}/usage/daily", response_model=UsageDailyOut)
def read_daily_usage(
    subscription_id: uuid.UUID,
    metric_key: Annotated[str, Query(min_length=1, max_length=100)],
    since: AwareDatetime,
    until: AwareDatetime,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> UsageDailyOut:
    """The per-UTC-day series for one metric over an explicit window.

    Both boundaries are required: an unbounded daily series is a full scan
    dressed up as a convenience, and a caller that cannot name its window
    cannot say what a "drop" is measured against.
    """
    rows = UsageService(session).daily(
        subscription_id,
        metric_key,
        actor=actor,
        since=since,
        until=until,
    )
    return UsageDailyOut(
        subscription_id=subscription_id,
        metric_key=metric_key.strip().lower(),
        since=since,
        until=until,
        days=[
            UsageDayOut(day=row.day, quantity=row.quantity, events=row.events)
            for row in rows
        ],
    )


@router.get(
    "/{subscription_id}/usage/estimate", response_model=UsageEstimateOut
)
def estimate_usage(
    subscription_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> UsageEstimateOut:
    """Price the current period's usage before it is invoiced (Phase 68).

    Metered usage is billed in arrears, so this is a projection: it uses the
    price in force at the period start and excludes discounts and tax.
    """
    estimate = estimate_current_period(
        session, subscription_id, actor=actor
    )
    return UsageEstimateOut(
        subscription_id=estimate.subscription_id,
        currency=estimate.currency,
        period_start=estimate.period_start,
        period_end=estimate.period_end,
        as_of=estimate.as_of,
        lines=[
            UsageEstimateLineOut(
                metric_key=line.metric_key,
                quantity=line.quantity,
                included_quantity=line.included_quantity,
                billable_quantity=line.billable_quantity,
                unit_amount_minor=line.unit_amount_minor,
                estimated_amount_minor=line.estimated_amount_minor,
                priced=line.priced,
            )
            for line in estimate.lines
        ],
        estimated_subtotal_minor=estimate.estimated_subtotal_minor,
        unpriced_metrics=estimate.unpriced_metrics,
    )
