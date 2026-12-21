"""Pydantic v2 schemas for payments and webhooks."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.payments import PaymentMethodKind, PaymentStatus


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    invoice_id: uuid.UUID
    customer_id: uuid.UUID
    gateway: str
    gateway_payment_id: str | None
    amount_minor: int
    currency: str
    status: PaymentStatus
    note: str | None
    payment_method: PaymentMethodKind | None
    payment_date: datetime | None
    decline_code: str | None
    decline_class: str | None
    decline_message: str | None
    created_at: datetime
    succeeded_at: datetime | None


class ManualPaymentCreate(BaseModel):
    amount_minor: int = Field(gt=0)
    note: str | None = Field(default=None, max_length=500)
    payment_method: PaymentMethodKind = PaymentMethodKind.bank_transfer
    payment_date: datetime | None = None


class CheckoutRequest(BaseModel):
    # Omitted -> GATEWAY_DEFAULT, which production requires to be a real
    # gateway. The field stays typed so an explicit unknown name is rejected
    # before any gateway code runs (Phase 76).
    gateway: Literal["mock", "chaos", "razorpay", "stripe"] | None = None


class CheckoutResponse(BaseModel):
    payment: PaymentOut
    checkout_url: str | None


class WebhookPayload(BaseModel):
    gateway_payment_id: str = Field(min_length=1, max_length=255)
    amount_minor: int = Field(gt=0)
    status: Literal["succeeded", "failed"] = "succeeded"
    # Phase 65: the gateway's reason for a failed charge. Optional so existing
    # integrations and the chaos driver keep working; the service classifies
    # it and bounds the stored length.
    decline_code: str | None = Field(default=None, max_length=50)
    decline_message: str | None = Field(default=None, max_length=500)


class RefundCreate(BaseModel):
    amount_minor: int = Field(gt=0)
    reason: str | None = Field(default=None, max_length=500)
    payment_id: uuid.UUID | None = None


class CreditNoteLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    description: str
    quantity: int
    unit_amount_minor: int
    amount_minor: int
    tax_minor: int
    position: int


class RefundOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    number: str
    invoice_id: uuid.UUID
    payment_id: uuid.UUID
    customer_id: uuid.UUID
    gateway: str
    gateway_payment_id: str | None
    gateway_refund_id: str | None = None
    amount_minor: int
    currency: str
    subtotal_minor: int | None = None
    tax_minor: int | None = None
    reason: str | None
    created_at: datetime
    lines: list[CreditNoteLineOut] = []
