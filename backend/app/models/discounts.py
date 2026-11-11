"""Discount/coupon model.

Percent discounts are currency-agnostic (basis points); fixed discounts are
denominated in one currency (minor units). ``duration`` controls how long a
subscription keeps the discount: ``once`` (first invoice only) or ``forever``.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class DiscountType(enum.StrEnum):
    percent = "percent"
    fixed = "fixed"


class DiscountDuration(enum.StrEnum):
    once = "once"
    forever = "forever"


class Discount(Base):
    __tablename__ = "discounts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    type: Mapped[DiscountType] = mapped_column(
        Enum(DiscountType, native_enum=False, length=10,
             values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    # percent: basis points (1000 = 10%); fixed: minor units.
    value: Mapped[int] = mapped_column(Integer, nullable=False)
    # Required for fixed discounts (minor units are currency-specific).
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    duration: Mapped[DiscountDuration] = mapped_column(
        Enum(DiscountDuration, native_enum=False, length=10,
             values_callable=lambda e: [m.value for m in e]),
        default=DiscountDuration.forever, nullable=False,
    )
    max_redemptions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    times_redeemed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
