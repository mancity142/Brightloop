"""Pydantic schemas for usage metering (Phase 63).

Timestamps are ``AwareDatetime`` on purpose: a naive timestamp has no defined
instant, and a usage window built from one would silently shift with the
server's timezone. The service re-checks the same rule so a direct call cannot
bypass the schema.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import AwareDatetime, BaseModel, Field

from app.services.usage_service import MAX_BATCH_SIZE


class UsageSampleIn(BaseModel):
    metric_key: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0)
    occurred_at: AwareDatetime
    idempotency_key: str | None = Field(default=None, max_length=200)


class UsageBatchIn(BaseModel):
    samples: list[UsageSampleIn] = Field(min_length=1, max_length=MAX_BATCH_SIZE)


class UsageIngestOut(BaseModel):
    accepted: int
    duplicates: int


class UsageMetricOut(BaseModel):
    metric_key: str
    quantity: int
    events: int
    first_occurred_at: datetime | None
    last_occurred_at: datetime | None


class UsageSummaryOut(BaseModel):
    subscription_id: uuid.UUID
    since: datetime | None
    until: datetime | None
    metrics: list[UsageMetricOut]


class UsageDayOut(BaseModel):
    day: date
    quantity: int
    events: int


class UsageDailyOut(BaseModel):
    subscription_id: uuid.UUID
    metric_key: str
    since: datetime
    until: datetime
    days: list[UsageDayOut]


class UsageEstimateLineOut(BaseModel):
    metric_key: str
    quantity: int
    included_quantity: int
    billable_quantity: int
    unit_amount_minor: int | None
    estimated_amount_minor: int | None
    priced: bool


class UsageEstimateOut(BaseModel):
    """A not-yet-invoiced projection of the current period's metered usage.

    ``estimated_subtotal_minor`` excludes discounts and tax; both are applied
    only when the real invoice is issued.
    """

    subscription_id: uuid.UUID
    currency: str
    period_start: datetime
    period_end: datetime | None
    as_of: datetime
    lines: list[UsageEstimateLineOut]
    estimated_subtotal_minor: int
    unpriced_metrics: list[str]
