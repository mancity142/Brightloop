"""Product catalog models: products, plans, prices and tax rates."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class PlanStatus(enum.StrEnum):
    draft = "draft"
    active = "active"
    archived = "archived"


class IntervalUnit(enum.StrEnum):
    day = "day"
    week = "week"
    month = "month"
    year = "year"


class StockMovementReason(enum.StrEnum):
    """Why a variant's stock changed. Only admins append these rows."""

    initial = "initial"
    restock = "restock"
    correction = "correction"
    write_off = "write_off"


class Product(Base):
    __tablename__ = "products"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Cost of goods sold snapshot for margin reporting (Sprint 2). Sales
    # prices live on ``prices``; margin = price - cost_price (both minor).
    cost_price_minor: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    variants: Mapped[list[ProductVariant]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )


class ProductVariant(Base):
    """A selectable product variant (e.g. Brand: Odoo).

    ``price_adjustment_minor`` is added to the plan price when the variant is
    selected. It is signed so a variant can be cheaper; the resulting unit
    price must still be positive. Quotes, subscriptions and invoice line
    items snapshot the label + adjustment so later catalog edits cannot
    rewrite an issued document.

    A variant can also be an inventory/seat dimension (Phase 78). When
    ``track_inventory`` is true, customers may only hold live subscriptions
    while ``stock_on_hand`` covers their frozen ``seats_total``. Stock itself
    changes only through the append-only :class:`StockMovement` ledger; live
    subscriptions are *reservations*, not stock movements, so cancelling or
    expiring one releases its seats without rewriting history.
    """

    __tablename__ = "product_variants"
    __table_args__ = (
        UniqueConstraint(
            "product_id", "name", name="uq_product_variants_product_name"
        ),
        CheckConstraint(
            "seats_per_unit >= 1", name="ck_product_variants_seats_per_unit"
        ),
        CheckConstraint(
            "stock_on_hand >= 0", name="ck_product_variants_stock_non_negative"
        ),
        Index("ix_product_variants_product_active", "product_id", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    attribute_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    attribute_value: Mapped[str | None] = mapped_column(String(255), nullable=True)
    price_adjustment_minor: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    # Inventory/seat dimension. ``seats_per_unit`` is how many seats one sold
    # unit consumes; a subscription freezes it so a later catalogue edit does
    # not change a live reservation. Untracked variants keep the Sprint 2
    # behaviour of being purely a price/presentation delta.
    seats_per_unit: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    track_inventory: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    stock_on_hand: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    product: Mapped[Product] = relationship(back_populates="variants")


class StockMovement(Base):
    """Append-only stock ledger for one variant (Phase 78).

    ``stock_on_hand`` on the variant is the current balance; every change is
    recorded here with the resulting balance so an operator can explain it.
    Rows are never updated or deleted: a database trigger rejects both, and
    the API only appends. Live subscriptions are reservations computed from
    ``subscriptions.seats_total``; they do not create movements.
    """

    __tablename__ = "stock_movements"
    __table_args__ = (
        CheckConstraint(
            "delta <> 0", name="ck_stock_movements_delta_non_zero"
        ),
        CheckConstraint(
            "stock_after >= 0", name="ck_stock_movements_balance_non_negative"
        ),
        CheckConstraint(
            "reason IN ('initial', 'restock', 'correction', 'write_off')",
            name="ck_stock_movements_reason",
        ),
        Index(
            "ix_stock_movements_variant_created",
            "variant_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    variant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("product_variants.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    delta: Mapped[int] = mapped_column(Integer, nullable=False)
    stock_after: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[StockMovementReason] = mapped_column(
        Enum(
            StockMovementReason,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
    )
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Plan(Base):
    __tablename__ = "plans"
    __table_args__ = (
        CheckConstraint(
            "minimum_quantity >= 1", name="ck_plans_minimum_quantity"
        ),
        CheckConstraint(
            "valid_to IS NULL OR valid_from IS NULL OR valid_to > valid_from",
            name="ck_plans_availability_window",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[PlanStatus] = mapped_column(
        Enum(PlanStatus, native_enum=False, length=20,
             values_callable=lambda e: [m.value for m in e]),
        default=PlanStatus.draft, nullable=False,
    )
    interval_unit: Mapped[IntervalUnit] = mapped_column(
        Enum(IntervalUnit, native_enum=False, length=10,
             values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    interval_count: Mapped[int] = mapped_column(Integer, nullable=False)
    trial_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Sell rules (Sprint 2). A plan may require a minimum seat quantity and
    # may only be sold inside an availability window. ``auto_close_on_end``
    # makes subscriptions created on the plan inherit ``valid_to`` as their
    # ``ends_at`` so billing expires them instead of renewing.
    minimum_quantity: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    valid_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    valid_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    auto_close_on_end: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Price(Base):
    """A fixed recurring amount for a plan in one currency.

    Prices are create-only: to change pricing, archive the price and create a
    new one so historical subscriptions keep pointing at their own price.
    """

    __tablename__ = "prices"
    __table_args__ = (
        Index(
            "uq_prices_plan_currency_active",
            "plan_id",
            "currency",
            unique=True,
            postgresql_where=text("is_archived = false"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("plans.id", ondelete="CASCADE"), index=True, nullable=False
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class UsagePrice(Base):
    """A metered price for one metric on one plan in one currency (Phase 68).

    A plan may combine a fixed recurring :class:`Price` with any number of
    metered prices. ``unit_amount_minor`` is the price of **one** metered unit,
    so a per-1,000 price is expressed as the per-unit minor amount by the
    caller. ``included_quantity`` is a per-period free allowance; usage below
    it is never invoiced.

    Prices are effective-dated rather than overwritten: ``created_at`` is the
    start and ``archived_at`` the end. Billing resolves the price in force at
    the *start* of the usage period, so a mid-period price change applies from
    the next period and an archived price still bills the period it governed.
    The partial unique index allows one live price per plan/currency/metric.
    """

    __tablename__ = "usage_prices"
    __table_args__ = (
        CheckConstraint(
            "unit_amount_minor > 0", name="ck_usage_prices_unit_positive"
        ),
        CheckConstraint(
            "included_quantity >= 0", name="ck_usage_prices_included_non_negative"
        ),
        CheckConstraint(
            "length(metric_key) > 0", name="ck_usage_prices_metric_present"
        ),
        Index(
            "uq_usage_prices_plan_currency_metric_active",
            "plan_id",
            "currency",
            "metric_key",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("plans.id", ondelete="CASCADE"), index=True, nullable=False
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    metric_key: Mapped[str] = mapped_column(String(100), nullable=False)
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    included_quantity: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PlanFeature(Base):
    """What a plan grants (Phase 51): a keyed limit, not a boolean guess.

    ``limit_value`` is ``None`` for unlimited, otherwise a non-negative
    integer quota. Presence of a row means the feature is granted; absence
    means it is not. The plan is the template; a customer's effective
    entitlements are resolved from their granting subscriptions at read
    time (never stored twice).
    """

    __tablename__ = "plan_features"
    __table_args__ = (
        UniqueConstraint("plan_id", "feature_key", name="uq_plan_features_plan_key"),
        CheckConstraint(
            "limit_value IS NULL OR limit_value >= 0",
            name="ck_plan_features_limit_non_negative",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("plans.id", ondelete="CASCADE"), index=True, nullable=False
    )
    feature_key: Mapped[str] = mapped_column(String(64), nullable=False)
    limit_value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TaxRate(Base):
    """Percentage expressed in basis points: 18% GST = 1800."""

    __tablename__ = "tax_rates"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    basis_points: Mapped[int] = mapped_column(Integer, nullable=False)
    jurisdiction: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
