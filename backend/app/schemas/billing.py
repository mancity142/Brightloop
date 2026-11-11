"""Pydantic v2 schemas for quotes and subscriptions."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.quotes import QuoteStatus
from app.models.subscriptions import SubscriptionStatus


class QuoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_id: uuid.UUID
    created_by_id: uuid.UUID | None
    plan_id: uuid.UUID
    price_id: uuid.UUID
    discount_id: uuid.UUID | None
    tax_rate_id: uuid.UUID | None
    quantity: int
    status: QuoteStatus
    currency: str
    unit_amount_minor: int
    subtotal_minor: int
    discount_minor: int
    tax_minor: int
    total_minor: int
    notes: str | None
    expires_at: datetime | None
    accepted_at: datetime | None
    created_at: datetime


class QuoteCreate(BaseModel):
    customer_id: uuid.UUID
    plan_id: uuid.UUID
    price_id: uuid.UUID
    discount_id: uuid.UUID | None = None
    tax_rate_id: uuid.UUID | None = None
    quantity: int = Field(default=1, ge=1, le=10_000)
    expires_in_days: int = Field(default=30, ge=1, le=365)
    notes: str | None = Field(default=None, max_length=2000)


class QuoteListParams(BaseModel):
    customer_id: uuid.UUID | None = None
    status: QuoteStatus | None = None


class SubscriptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_id: uuid.UUID
    plan_id: uuid.UUID
    price_id: uuid.UUID
    discount_id: uuid.UUID | None
    tax_rate_id: uuid.UUID | None
    quote_id: uuid.UUID | None
    quantity: int
    currency: str
    unit_amount_minor: int
    status: SubscriptionStatus
    trial_ends_at: datetime | None
    current_period_start: datetime | None
    current_period_end: datetime | None
    canceled_at: datetime | None
    canceled_reason: str | None
    created_at: datetime


class SubscriptionCreate(BaseModel):
    customer_id: uuid.UUID
    plan_id: uuid.UUID
    price_id: uuid.UUID
    tax_rate_id: uuid.UUID | None = None
    discount_id: uuid.UUID | None = None
    quantity: int = Field(default=1, ge=1, le=10_000)


class SubscriptionUpdate(BaseModel):
    quantity: int = Field(ge=1, le=10_000)


class CancelRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)
