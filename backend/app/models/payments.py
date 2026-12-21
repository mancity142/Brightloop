"""Payment models: attempted captures (payments), refunds and saved methods.

``(gateway, gateway_payment_id)`` is unique so webhook replays cannot create
double payments; manual payments have no gateway reference. Refunds are
immutable staff-recorded allocations against succeeded payments.

PCI-DSS (Sprint 3): ``PaymentMethod`` stores only the *tokenized* reference a
gateway returned (``pm_...``/``token_...``) plus non-sensitive display
metadata (brand, last four digits, expiry). Raw card numbers, CVVs and bank
credentials never enter this process and cannot be persisted by these models.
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
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class PaymentStatus(enum.StrEnum):
    pending = "pending"
    succeeded = "succeeded"
    failed = "failed"
    refunded = "refunded"
    # The gateway captured money for a Payment Link whose invoice was already
    # settled or voided. The capture is recorded (it is real money) but it is
    # deliberately NOT credited, so the ledger never double-counts it.
    unapplied = "unapplied"


class PaymentMethodKind(enum.StrEnum):
    """How an off-platform payment reached the business (Sprint 2).

    Renamed from ``PaymentMethod`` in Sprint 3 so the name can describe a
    persisted, tokenized saved method instead of the kind of payment.
    """

    bank_transfer = "bank_transfer"
    cash = "cash"
    check = "check"
    wire = "wire"
    card = "card"
    upi = "upi"
    other = "other"


class SavedPaymentMethodStatus(enum.StrEnum):
    active = "active"
    removed = "removed"


class DeclineClass(enum.StrEnum):
    """What a gateway decline means for collection strategy (Phase 65).

    ``soft`` declines are transient: asking the customer to retry is
    reasonable. ``hard`` declines need a different instrument before a retry
    can succeed. ``no_retry`` declines must never be retried on the same
    instrument (lost, stolen, fraudulent). The class is stored on the payment
    so history is not rewritten when the classification table changes.
    """

    soft = "soft"
    hard = "hard"
    no_retry = "no_retry"


class PaymentMethod(Base):
    """A tokenized, reusable payment method (Sprint 3).

    Only gateway tokens are stored. ``gateway_method_id`` is the opaque id the
    gateway returns (Stripe ``pm_...``, Razorpay card/token id); the brand,
    last four digits and expiry are display metadata that is not sensitive on
    its own. ``(gateway, gateway_method_id)`` is unique so re-attaching the
    same token never creates a duplicate instrument.
    """

    __tablename__ = "payment_methods"
    __table_args__ = (
        UniqueConstraint(
            "gateway", "gateway_method_id", name="uq_payment_methods_gateway_token"
        ),
        CheckConstraint(
            "status IN ('active', 'removed')",
            name="ck_payment_methods_status",
        ),
        CheckConstraint(
            "last4 IS NULL OR (length(last4) = 4 AND last4 ~ '^[0-9]{4}$')",
            name="ck_payment_methods_last4",
        ),
        CheckConstraint(
            "exp_month IS NULL OR (exp_month >= 1 AND exp_month <= 12)",
            name="ck_payment_methods_exp_month",
        ),
        CheckConstraint(
            "exp_year IS NULL OR (exp_year >= 2000 AND exp_year <= 2100)",
            name="ck_payment_methods_exp_year",
        ),
        Index("ix_payment_methods_customer_status", "customer_id", "status"),
        # At most one default per customer is enforced by the service layer
        # (it must flip the old default in the same transaction); a partial
        # unique index would make that flip order-sensitive.
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    gateway: Mapped[str] = mapped_column(String(30), nullable=False)
    gateway_customer_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    gateway_method_id: Mapped[str] = mapped_column(String(255), nullable=False)
    brand: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    exp_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exp_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_default: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    status: Mapped[SavedPaymentMethodStatus] = mapped_column(
        Enum(
            SavedPaymentMethodStatus,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=SavedPaymentMethodStatus.active,
        server_default="active",
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'succeeded', 'failed', 'refunded', "
            "'unapplied')",
            name="ck_payments_status",
        ),
        Index(
            "uq_payments_gateway_reference",
            "gateway",
            "gateway_payment_id",
            unique=True,
            postgresql_where=None,
        ),
        Index("ix_payments_status_succeeded", "status", "succeeded_at"),
        Index("ix_payments_decline_class_created", "decline_class", "created_at"),
        # Sprint 2 finance/AR reporting: customer statements and aging.
        Index("ix_payments_customer_created", "customer_id", "created_at"),
        CheckConstraint(
            "decline_class IS NULL OR decline_class IN "
            "('soft', 'hard', 'no_retry')",
            name="ck_payments_decline_class",
        ),
        CheckConstraint(
            "payment_method IS NULL OR payment_method IN "
            "('bank_transfer', 'cash', 'check', 'wire', 'card', 'upi', 'other')",
            name="ck_payments_payment_method",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    gateway: Mapped[str] = mapped_column(String(30), nullable=False)
    gateway_payment_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[PaymentStatus] = mapped_column(
        Enum(PaymentStatus, native_enum=False, length=20,
             values_callable=lambda e: [m.value for m in e]),
        default=PaymentStatus.pending, index=True, nullable=False,
    )
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Off-platform payment evidence (Sprint 2). ``payment_date`` is the
    # value date from the bank statement / receipt and may be backdated;
    # ``created_at``/``succeeded_at`` remain the recording audit timestamps.
    payment_method: Mapped[PaymentMethodKind | None] = mapped_column(
        Enum(
            PaymentMethodKind,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=True,
    )
    payment_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Decline evidence (Phase 65). All three are NULL for a payment that was
    # never declined and for manual payments. ``decline_code`` keeps the raw
    # gateway code verbatim (bounded), while ``decline_class`` is the
    # decision-relevant classification captured at the time of the decline.
    decline_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    decline_class: Mapped[DeclineClass | None] = mapped_column(
        Enum(
            DeclineClass,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=True,
    )
    decline_message: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    succeeded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Refund(Base):
    """A staff-recorded refund against a succeeded payment (DECISIONS-028).

    A refund request is allocated FIFO across the invoice's succeeded
    payments; each allocation becomes one immutable row referencing exactly
    one payment, with a sequential credit-note number (``CN-``). Gateway
    identity is copied from the payment so the row stays self-describing.
    Money is never recomputed here - amounts are recorded facts.
    """

    __tablename__ = "refunds"
    __table_args__ = (
        Index("ix_refunds_invoice_created", "invoice_id", "created_at"),
        Index("ix_refunds_customer_created", "customer_id", "created_at"),
        Index("ix_refunds_payment_id", "payment_id"),
        CheckConstraint(
            "subtotal_minor IS NULL OR subtotal_minor >= 0",
            name="ck_refunds_subtotal_non_negative",
        ),
        CheckConstraint(
            "tax_minor IS NULL OR tax_minor >= 0",
            name="ck_refunds_tax_non_negative",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    number: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=False
    )
    payment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("payments.id", ondelete="RESTRICT"), nullable=False
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    gateway: Mapped[str] = mapped_column(String(30), nullable=False)
    gateway_payment_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The gateway's own refund reference, when the refund was executed through
    # the gateway. NULL for manual payments and rows predating Sprint 3.
    gateway_refund_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    # Proportional tax reversal (Sprint 3). NULL only on rows that predate the
    # credit-note breakdown; every new refund sets subtotal + tax == amount.
    subtotal_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tax_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Immutable credit-note document snapshot, written at refund time. The
    # deterministic ``CN-000001.pdf`` renders only this object.
    billing_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    lines: Mapped[list[CreditNoteLine]] = relationship(
        back_populates="refund",
        cascade="all, delete-orphan",
        order_by="CreditNoteLine.position",
        lazy="selectin",
    )


class CreditNoteLine(Base):
    """One immutable line on a credit note (refund).

    The refund amount is split proportionally across the invoice's frozen line
    items; each line carries its net amount and the tax reversed with it. The
    rows are evidence, not a recomputation source: like invoice line items they
    can never be updated or deleted.
    """

    __tablename__ = "credit_note_lines"
    __table_args__ = (
        Index("ix_credit_note_lines_refund", "refund_id", "position"),
        CheckConstraint(
            "quantity >= 0", name="ck_credit_note_lines_quantity_non_negative"
        ),
        CheckConstraint(
            "amount_minor >= 0", name="ck_credit_note_lines_amount_non_negative"
        ),
        CheckConstraint(
            "tax_minor >= 0", name="ck_credit_note_lines_tax_non_negative"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    refund_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("refunds.id", ondelete="CASCADE"), nullable=False
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[int] = mapped_column(BigInteger, nullable=False)
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_minor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    refund: Mapped[Refund] = relationship(back_populates="lines")
