"""Payment models: attempted captures (payments) and refunds.

``(gateway, gateway_payment_id)`` is unique so webhook replays cannot create
double payments; manual payments have no gateway reference. Refunds are
immutable staff-recorded allocations against succeeded payments.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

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


class PaymentMethod(enum.StrEnum):
    """How an off-platform payment reached the business (Sprint 2)."""

    bank_transfer = "bank_transfer"
    cash = "cash"
    check = "check"
    wire = "wire"
    card = "card"
    upi = "upi"
    other = "other"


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
    payment_method: Mapped[PaymentMethod | None] = mapped_column(
        Enum(
            PaymentMethod,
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
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
