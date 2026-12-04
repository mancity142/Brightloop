"""Pydantic v2 schemas for invoices."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.invoices import InvoiceStatus


class InvoiceLineItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    description: str
    quantity: int
    unit_amount_minor: int
    amount_minor: int
    metric_key: str | None = None


class InvoiceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    number: str
    subscription_id: uuid.UUID
    customer_id: uuid.UUID
    currency: str
    period_start: datetime
    period_end: datetime
    subtotal_minor: int
    discount_minor: int
    tax_minor: int
    total_minor: int
    amount_paid_minor: int
    status: InvoiceStatus
    kind: str
    issued_at: datetime
    due_date: datetime
    paid_at: datetime | None
    voided_at: datetime | None


class MessageResponse(BaseModel):
    message: str
