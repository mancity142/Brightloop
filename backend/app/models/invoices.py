"""Invoice models: invoices, line items and the document-number counter.

Invoices are issued open at the start of a billing period (prepaid model).
All monetary fields are integer minor-unit snapshots.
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
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class InvoiceStatus(enum.StrEnum):
    open = "open"
    paid = "paid"
    void = "void"


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'paid', 'void')",
            name="ck_invoices_status",
        ),
        CheckConstraint(
            "kind IN ('subscription', 'proration', 'usage')",
            name="ck_invoices_kind",
        ),
        Index("ix_invoices_subscription_status", "subscription_id", "status"),
        # Phase 9 (DECISIONS-020): hot-path indexes for 100k-row workloads.
        Index("ix_invoices_customer_issued", "customer_id", "issued_at"),
        # Sprint 2 finance/AR reporting: period filters and aging scans.
        Index("ix_invoices_issued_at", "issued_at"),
        Index(
            "ix_invoices_open_due",
            "due_date",
            postgresql_where=text("status = 'open'"),
        ),
        # Phase 76: one recurring invoice per subscription period. Usage and
        # proration invoices legitimately share a period with the recurring
        # invoice, so the uniqueness is partial by ``kind``. The row lock in
        # the billing cycle remains the first defence; this is the database
        # backstop against a second recurring invoice for the same window.
        Index(
            "uq_invoices_subscription_period",
            "subscription_id",
            "period_start",
            "period_end",
            unique=True,
            postgresql_where=text("kind = 'subscription'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    number: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)

    # The billing period this invoice covers.
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    subtotal_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    discount_minor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    tax_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_paid_minor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)

    status: Mapped[InvoiceStatus] = mapped_column(
        Enum(InvoiceStatus, native_enum=False, length=20,
             values_callable=lambda e: [m.value for m in e]),
        default=InvoiceStatus.open, index=True, nullable=False,
    )
    # What the invoice covers: a recurring period, a mid-period proration, or
    # metered usage billed in arrears (Phase 68). Kept separate from status so
    # reporting can tell a subscription invoice from a usage invoice.
    kind: Mapped[str] = mapped_column(
        String(20), default="subscription", server_default="subscription",
        nullable=False,
    )
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    due_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Last time the invoice email was sent by staff (Sprint 2). Issuance
    # queues the first email; this records an explicit send/re-send action.
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Dunning holdout arm (Sprint 4), assigned once on the first ladder
    # encounter and kept stable afterwards: ``True`` means the invoice is in
    # the no-dunning control arm, ``False`` the treated arm, ``NULL`` not yet
    # seen by the ladder (the recovery report then derives it from the hash).
    dunning_holdout: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # Immutable financial document snapshot, written at issuance (Phase 56).
    # PDF rendering reads only this object: later catalog/customer edits can
    # never change an already-issued invoice. ``None`` only for invoices
    # created before the snapshot migration.
    billing_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    line_items: Mapped[list[InvoiceLineItem]] = relationship(
        back_populates="invoice",
        cascade="all, delete-orphan",
        order_by="InvoiceLineItem.id",
        lazy="selectin",
    )


class InvoiceLineItem(Base):
    __tablename__ = "invoice_line_items"
    __table_args__ = (
        CheckConstraint(
            "seats_per_unit >= 0",
            name="ck_invoice_line_items_seats_per_unit",
        ),
        CheckConstraint(
            "seats_total >= 0", name="ck_invoice_line_items_seats_total"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), index=True, nullable=False
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    # BigInteger: a metered line can legitimately exceed 2^31 units.
    quantity: Mapped[int] = mapped_column(BigInteger, nullable=False)
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Set only on metered usage lines; the metric that produced the charge.
    metric_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Frozen variant evidence (Sprint 2); NULL for usage lines and rows that
    # predate variants.
    variant_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    variant_price_adjustment_minor: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    # Frozen seat evidence (Phase 78). Zero on usage and money-only proration
    # lines, which are not seat purchases.
    seats_per_unit: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    seats_total: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )

    invoice: Mapped[Invoice] = relationship(back_populates="line_items")


class DocumentCounter(Base):
    """Row-locked sequence holder for document numbers (invoices for now)."""

    __tablename__ = "document_counters"

    name: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
