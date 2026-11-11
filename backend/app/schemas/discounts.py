"""Pydantic v2 schemas for discounts."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.discounts import DiscountDuration, DiscountType


class DiscountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    type: DiscountType
    value: int
    currency: str | None
    duration: DiscountDuration
    max_redemptions: int | None
    times_redeemed: int
    expires_at: datetime | None
    is_active: bool


class DiscountCreate(BaseModel):
    code: str = Field(min_length=3, max_length=40)
    name: str = Field(min_length=1, max_length=255)
    type: DiscountType
    value: int = Field(gt=0)
    currency: str | None = None
    duration: DiscountDuration = DiscountDuration.forever
    max_redemptions: int | None = Field(default=None, ge=1)
    expires_at: datetime | None = None


class DiscountUpdate(BaseModel):
    is_active: bool | None = None
