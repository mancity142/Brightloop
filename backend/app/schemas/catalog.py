"""Pydantic v2 schemas for the product catalog."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.catalog import IntervalUnit, PlanStatus, StockMovementReason


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    cost_price_minor: int
    is_archived: bool
    created_at: datetime
    updated_at: datetime


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    cost_price_minor: int = Field(default=0, ge=0)


class ProductUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    cost_price_minor: int | None = Field(default=None, ge=0)
    is_archived: bool | None = None


class ProductVariantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    name: str
    attribute_name: str | None
    attribute_value: str | None
    price_adjustment_minor: int
    seats_per_unit: int
    track_inventory: bool
    stock_on_hand: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class ProductVariantCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    attribute_name: str | None = Field(default=None, max_length=100)
    attribute_value: str | None = Field(default=None, max_length=255)
    price_adjustment_minor: int = 0
    seats_per_unit: int = Field(default=1, ge=1, le=10_000)
    track_inventory: bool = False
    # Initial stock is only meaningful for a tracked variant; it is recorded
    # as the first append-only movement.
    stock_on_hand: int = Field(default=0, ge=0, le=1_000_000)
    is_active: bool = True


class ProductVariantUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    attribute_name: str | None = Field(default=None, max_length=100)
    attribute_value: str | None = Field(default=None, max_length=255)
    price_adjustment_minor: int | None = None
    seats_per_unit: int | None = Field(default=None, ge=1, le=10_000)
    track_inventory: bool | None = None
    is_active: bool | None = None


class StockAdjustmentCreate(BaseModel):
    """Append one stock movement; never a direct balance edit."""

    delta: int = Field(
        ge=-1_000_000,
        le=1_000_000,
        description="Signed change; must leave stock non-negative.",
    )
    reason: Literal["restock", "correction", "write_off"]
    note: str | None = Field(default=None, max_length=500)


class StockMovementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    variant_id: uuid.UUID
    delta: int
    stock_after: int
    reason: StockMovementReason
    note: str | None
    created_by_id: uuid.UUID | None
    created_at: datetime


class VariantStockOut(BaseModel):
    """Current stock and the live reservation derived from subscriptions."""

    variant_id: uuid.UUID
    track_inventory: bool
    seats_per_unit: int
    stock_on_hand: int
    reserved_seats: int
    available_seats: int


class AvailablePlanOut(BaseModel):
    """A plan a customer may switch to: active, with a live price."""

    plan_id: uuid.UUID
    plan_name: str
    product_name: str
    interval_unit: IntervalUnit
    interval_count: int
    price_id: uuid.UUID
    currency: str
    unit_amount_minor: int


class PlanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    name: str
    description: str | None
    status: PlanStatus
    interval_unit: IntervalUnit
    interval_count: int
    trial_days: int
    minimum_quantity: int
    valid_from: datetime | None
    valid_to: datetime | None
    auto_close_on_end: bool
    created_at: datetime
    updated_at: datetime


class PlanCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    interval_unit: IntervalUnit
    interval_count: int = Field(default=1, ge=1, le=365)
    trial_days: int = Field(default=0, ge=0, le=365)
    minimum_quantity: int = Field(default=1, ge=1)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    auto_close_on_end: bool = False


class PlanUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    trial_days: int | None = Field(default=None, ge=0, le=365)
    minimum_quantity: int | None = Field(default=None, ge=1)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    # A ``null`` date means "leave unchanged" for a PATCH, so removing an
    # existing window needs an explicit flag (Sprint 2).
    clear_valid_from: bool = False
    clear_valid_to: bool = False
    auto_close_on_end: bool | None = None
    status: PlanStatus | None = None


class PriceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    plan_id: uuid.UUID
    currency: str
    unit_amount_minor: int
    is_archived: bool
    created_at: datetime


class PriceCreate(BaseModel):
    currency: str = Field(min_length=3, max_length=3)
    unit_amount_minor: int = Field(gt=0)


class UsagePriceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    plan_id: uuid.UUID
    currency: str
    metric_key: str
    unit_amount_minor: int
    included_quantity: int
    archived_at: datetime | None
    created_at: datetime


class UsagePriceCreate(BaseModel):
    currency: str = Field(min_length=3, max_length=3)
    metric_key: str = Field(min_length=1, max_length=100)
    unit_amount_minor: int = Field(gt=0)
    included_quantity: int = Field(default=0, ge=0)


class TaxRateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    basis_points: int
    jurisdiction: str | None
    is_default: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime


class TaxRateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    basis_points: int = Field(ge=0, le=10_000)
    jurisdiction: str | None = None
    is_default: bool = False


class TaxRateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    basis_points: int | None = Field(default=None, ge=0, le=10_000)
    jurisdiction: str | None = None
    is_default: bool | None = None
    is_active: bool | None = None
