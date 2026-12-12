"""Quote model: a priced offer built from catalog plan + price (+ tax).

All monetary fields are integer minor-unit snapshots taken at creation time so
later catalog changes cannot alter an outstanding offer.
"""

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
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class QuoteStatus(enum.StrEnum):
    draft = "draft"
    sent = "sent"
    accepted = "accepted"
    declined = "declined"
    expired = "expired"


class QuoteTemplate(Base):
    """Reusable quote defaults: plan, validity and payment terms (Sprint 2).

    Template line items prefill a new quote's editable lines. The template is
    never referenced by an issued quote for pricing: creation copies the
    values, so later template edits cannot rewrite an outstanding offer.
    """

    __tablename__ = "quote_templates"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    default_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("plans.id"), nullable=True
    )
    default_validity_days: Mapped[int] = mapped_column(
        Integer, default=30, server_default="30", nullable=False
    )
    default_payment_terms_days: Mapped[int | None] = mapped_column(
        Integer, nullable=True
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

    line_items: Mapped[list[QuoteTemplateLineItem]] = relationship(
        back_populates="template", cascade="all, delete-orphan"
    )


class QuoteTemplateLineItem(Base):
    __tablename__ = "quote_template_line_items"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    template_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("quote_templates.id", ondelete="CASCADE"), index=True, nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("products.id"), nullable=False
    )
    variant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("product_variants.id"), nullable=True
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_rate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tax_rates.id"), nullable=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    template: Mapped[QuoteTemplate] = relationship(back_populates="line_items")


class Quote(Base):
    __tablename__ = "quotes"
    __table_args__ = (
        CheckConstraint(
            "seats_per_unit >= 1", name="ck_quotes_seats_per_unit"
        ),
        CheckConstraint("seats_total >= 0", name="ck_quotes_seats_total"),
        Index("ix_quotes_customer_created", "customer_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Human-readable sequential identifier (QT-000001). Nullable only for
    # rows created before Sprint 2; the migration backfills them.
    number: Mapped[str | None] = mapped_column(
        String(32), unique=True, nullable=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"), index=True, nullable=False
    )
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("quote_templates.id"), nullable=True
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plans.id"), nullable=False)
    price_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prices.id"), nullable=False)
    discount_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("discounts.id"), index=True, nullable=True
    )
    tax_rate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tax_rates.id"), nullable=True
    )
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # Optional product variant snapshot for the single-plan quote path. The
    # per-line snapshot on ``QuoteLineItem`` is authoritative for multi-line
    # quotes; these columns keep the legacy API shape useful.
    variant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("product_variants.id"), nullable=True
    )
    variant_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    variant_price_adjustment_minor: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    # Seat snapshot for the header's single-plan path (Phase 78).
    seats_per_unit: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    seats_total: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    # Per-document terms. ``None`` falls back to config.invoice_due_days when
    # the accepted quote becomes a subscription.
    payment_terms_days: Mapped[int | None] = mapped_column(Integer, nullable=True)

    status: Mapped[QuoteStatus] = mapped_column(
        Enum(QuoteStatus, native_enum=False, length=20,
             values_callable=lambda e: [m.value for m in e]),
        default=QuoteStatus.draft, index=True, nullable=False,
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)

    # Snapshots (integer minor units) computed server-side at creation.
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    subtotal_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    discount_minor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    tax_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)

    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    line_items: Mapped[list[QuoteLineItem]] = relationship(
        back_populates="quote",
        cascade="all, delete-orphan",
        order_by="QuoteLineItem.position",
    )


class QuoteLineItem(Base):
    """One priced quote line (product + optional variant + quantity).

    Money columns are integer minor-unit snapshots. ``line_total_minor`` is
    the line's net + tax after its share of the quote-level discount.
    """

    __tablename__ = "quote_line_items"
    __table_args__ = (
        CheckConstraint(
            "seats_per_unit >= 1", name="ck_quote_line_items_seats_per_unit"
        ),
        CheckConstraint(
            "seats_total >= 0", name="ck_quote_line_items_seats_total"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    quote_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("quotes.id", ondelete="CASCADE"), index=True, nullable=False
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("products.id"), nullable=True
    )
    variant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("product_variants.id"), nullable=True
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_rate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tax_rates.id"), nullable=True
    )
    tax_basis_points: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    line_subtotal_minor: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    discount_minor: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    tax_minor: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    line_total_minor: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    variant_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    variant_price_adjustment_minor: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    seats_per_unit: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    seats_total: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    position: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    quote: Mapped[Quote] = relationship(back_populates="line_items")
