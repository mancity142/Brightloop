"""Pydantic v2 schemas for quotes and subscriptions."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.quotes import QuoteStatus
from app.models.subscriptions import SubscriptionStatus
from app.schemas.invoices import InvoiceOut


class QuoteLineItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID | None
    variant_id: uuid.UUID | None
    description: str
    quantity: int
    unit_amount_minor: int
    tax_rate_id: uuid.UUID | None
    tax_basis_points: int
    line_subtotal_minor: int
    discount_minor: int
    tax_minor: int
    line_total_minor: int
    variant_label: str | None
    variant_price_adjustment_minor: int
    seats_per_unit: int
    seats_total: int
    position: int


class QuoteLineItemCreate(BaseModel):
    product_id: uuid.UUID
    variant_id: uuid.UUID | None = None
    description: str | None = Field(default=None, max_length=500)
    quantity: int = Field(default=1, ge=1, le=1_000_000)
    # Optional: when omitted, the variant adjustment is applied to a price
    # resolved from the quote's plan/price for the matching product.
    unit_amount_minor: int | None = Field(default=None, gt=0)
    tax_rate_id: uuid.UUID | None = None


class QuoteTemplateLineItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    variant_id: uuid.UUID | None
    description: str
    quantity: int
    unit_amount_minor: int
    tax_rate_id: uuid.UUID | None
    position: int


class QuoteTemplateLineItemCreate(BaseModel):
    product_id: uuid.UUID
    variant_id: uuid.UUID | None = None
    description: str = Field(min_length=1, max_length=500)
    quantity: int = Field(default=1, ge=1, le=1_000_000)
    unit_amount_minor: int = Field(gt=0)
    tax_rate_id: uuid.UUID | None = None
    position: int = Field(default=0, ge=0)


class QuoteTemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    default_plan_id: uuid.UUID | None
    default_validity_days: int
    default_payment_terms_days: int | None
    is_active: bool
    created_at: datetime
    updated_at: datetime
    line_items: list[QuoteTemplateLineItemOut] = []


class QuoteTemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    default_plan_id: uuid.UUID | None = None
    default_validity_days: int = Field(default=30, ge=1, le=365)
    default_payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    is_active: bool = True
    line_items: list[QuoteTemplateLineItemCreate] = []


class QuoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    number: str | None
    customer_id: uuid.UUID
    created_by_id: uuid.UUID | None
    template_id: uuid.UUID | None
    plan_id: uuid.UUID
    price_id: uuid.UUID
    discount_id: uuid.UUID | None
    tax_rate_id: uuid.UUID | None
    quantity: int
    variant_id: uuid.UUID | None
    variant_label: str | None
    variant_price_adjustment_minor: int
    seats_per_unit: int
    seats_total: int
    payment_terms_days: int | None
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
    line_items: list[QuoteLineItemOut] = []


class QuoteCreate(BaseModel):
    customer_id: uuid.UUID
    plan_id: uuid.UUID
    price_id: uuid.UUID
    discount_id: uuid.UUID | None = None
    tax_rate_id: uuid.UUID | None = None
    quantity: int = Field(default=1, ge=1, le=10_000)
    variant_id: uuid.UUID | None = None
    template_id: uuid.UUID | None = None
    payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    # ``None`` falls back to the selected template's default validity, then 30.
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    notes: str | None = Field(default=None, max_length=2000)
    line_items: list[QuoteLineItemCreate] = []


class QuoteListParams(BaseModel):
    customer_id: uuid.UUID | None = None
    status: QuoteStatus | None = None


class SubscriptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    number: str | None
    customer_id: uuid.UUID
    plan_id: uuid.UUID
    price_id: uuid.UUID
    discount_id: uuid.UUID | None
    tax_rate_id: uuid.UUID | None
    quote_id: uuid.UUID | None
    quantity: int
    currency: str
    unit_amount_minor: int
    variant_id: uuid.UUID | None
    variant_label: str | None
    variant_price_adjustment_minor: int
    seats_per_unit: int
    seats_total: int
    payment_terms_days: int | None
    ends_at: datetime | None
    status: SubscriptionStatus
    trial_ends_at: datetime | None
    current_period_start: datetime | None
    current_period_end: datetime | None
    canceled_at: datetime | None
    canceled_reason: str | None
    cancel_at_period_end: bool
    created_at: datetime


class SubscriptionCreate(BaseModel):
    customer_id: uuid.UUID
    plan_id: uuid.UUID
    price_id: uuid.UUID
    tax_rate_id: uuid.UUID | None = None
    discount_id: uuid.UUID | None = None
    quantity: int = Field(default=1, ge=1, le=10_000)
    variant_id: uuid.UUID | None = None
    payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    ends_at: datetime | None = None


class SubscriptionUpdate(BaseModel):
    quantity: int = Field(ge=1, le=10_000)


class PlanChangeRequest(BaseModel):
    """Request a plan/price/quantity change (preview or commit).

    ``price_id`` defaults to the plan's active price in the subscription
    currency; ``quantity`` defaults to the current quantity.
    """

    plan_id: uuid.UUID
    price_id: uuid.UUID | None = None
    quantity: int | None = Field(default=None, ge=1, le=10_000)


class MoneyBreakdown(BaseModel):
    subtotal_minor: int
    discount_minor: int
    tax_minor: int
    total_minor: int


class NextInvoicePreview(BaseModel):
    period_start: datetime
    period_end: datetime
    due_date: datetime
    subtotal_minor: int
    discount_minor: int
    tax_minor: int
    total_minor: int


class PlanChangePreviewOut(BaseModel):
    """What a plan change will cost before anything is committed.

    ``charge_today`` is the invoice the commit would create right now.
    ``credit_forfeited_minor`` is unused value on the current plan that
    the customer gives up (policy: unused time is never refunded,
    DECISIONS-051) - the UI must show this before confirming.
    """

    subscription_id: uuid.UUID
    currency: str
    effective: str
    current_plan_id: uuid.UUID
    current_price_id: uuid.UUID
    current_unit_amount_minor: int
    current_quantity: int
    new_plan_id: uuid.UUID
    new_price_id: uuid.UUID
    new_unit_amount_minor: int
    new_quantity: int
    period_start: datetime
    period_end: datetime
    remaining_seconds: int
    period_seconds: int
    old_remaining_value_minor: int
    new_remaining_value_minor: int
    charge_today: MoneyBreakdown
    credit_forfeited_minor: int
    next_invoice: NextInvoicePreview


class PlanChangeOut(BaseModel):
    subscription: SubscriptionOut
    invoice: InvoiceOut | None = None
    preview: PlanChangePreviewOut


class PlanChangeHistoryOut(BaseModel):
    """One committed plan change (Phase 66). Append-only history."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    subscription_id: uuid.UUID
    customer_id: uuid.UUID
    from_plan_id: uuid.UUID | None
    from_price_id: uuid.UUID | None
    to_plan_id: uuid.UUID
    to_price_id: uuid.UUID
    from_unit_amount_minor: int
    from_quantity: int
    to_unit_amount_minor: int
    to_quantity: int
    currency: str
    mrr_delta_minor: int
    change_kind: str
    proration_invoice_id: uuid.UUID | None
    actor_id: uuid.UUID | None
    created_at: datetime


class CancelRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)
    # Keep service until the end of the paid period (trial end for a trial).
    # Immediate cancellation is the default for backwards compatibility.
    at_period_end: bool = False
