"""Pydantic v2 schemas for the product catalog."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.catalog import IntervalUnit, PlanStatus


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    is_archived: bool
    created_at: datetime
    updated_at: datetime


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None


class ProductUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    is_archived: bool | None = None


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
    created_at: datetime
    updated_at: datetime


class PlanCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    interval_unit: IntervalUnit
    interval_count: int = Field(default=1, ge=1, le=365)
    trial_days: int = Field(default=0, ge=0, le=365)


class PlanUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    trial_days: int | None = Field(default=None, ge=0, le=365)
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
