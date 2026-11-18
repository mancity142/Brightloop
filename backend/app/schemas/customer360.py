"""Schemas for the Customer 360 overview (Phase 46)."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel

from app.models.subscriptions import SubscriptionStatus
from app.schemas.auth import UserOut
from app.schemas.invoices import InvoiceOut
from app.schemas.payments import PaymentOut, RefundOut


class CustomerSubscriptionRow(BaseModel):
    id: uuid.UUID
    plan_name: str
    product_name: str
    status: SubscriptionStatus
    quantity: int
    unit_amount_minor: int
    currency: str
    current_period_start: datetime | None
    current_period_end: datetime | None
    trial_ends_at: datetime | None


class CustomerAmount(BaseModel):
    currency: str
    amount_minor: int


class CustomerTotals(BaseModel):
    """Computed strictly from recorded rows - nothing estimated."""

    paid: list[CustomerAmount]
    refunded: list[CustomerAmount]
    open_balance: list[CustomerAmount]
    overdue_invoices: int
    active_subscriptions: int


class CustomerOverviewOut(BaseModel):
    customer: UserOut
    subscriptions: list[CustomerSubscriptionRow]
    invoices: list[InvoiceOut]
    payments: list[PaymentOut]
    refunds: list[RefundOut]
    totals: CustomerTotals
