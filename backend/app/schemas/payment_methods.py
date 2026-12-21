"""Pydantic v2 schemas for saved, tokenized payment methods (Sprint 3)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.payments import SavedPaymentMethodStatus


class PaymentMethodOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_id: uuid.UUID
    gateway: str
    gateway_customer_id: str | None
    brand: str | None
    last4: str | None
    exp_month: int | None
    exp_year: int | None
    is_default: bool
    status: SavedPaymentMethodStatus
    created_at: datetime


class PaymentMethodAttach(BaseModel):
    """Attach a tokenized method the gateway's client flow already produced.

    Only the opaque gateway token is accepted. A raw card number (12-19
    digits) is rejected by the service before it can reach the database.
    """

    customer_id: uuid.UUID | None = None
    gateway: Literal["mock", "chaos", "razorpay", "stripe"]
    gateway_method_id: str = Field(min_length=1, max_length=255)
    gateway_customer_id: str | None = Field(default=None, max_length=255)
    brand: str | None = Field(default=None, max_length=40)
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    exp_month: int | None = Field(default=None, ge=1, le=12)
    exp_year: int | None = Field(default=None, ge=2000, le=2100)
    make_default: bool = True
