"""Straight-line revenue recognition schedule (Sprint 3).

ASC 606 / IFRS 15: a prepaid multi-month or annual invoice is cash collected
up front, but revenue is earned over the service period. One row per calendar
month of the invoice's service window records the amount recognized in that
month and the deferred balance remaining after it.

Rows are written once, when the invoice becomes paid, and then change only
through an audited refund adjustment (Sprint 4): a partial refund reduces the
contract total and re-amortizes future months prospectively in the same
transaction, recording a ``revenue_schedule_adjustments`` row. A full refund
reopens the invoice and drops the schedule. At every point the sum of
``recognized_minor`` over an invoice equals the current contract total; the
final row carries the rounding remainder so no minor unit is lost.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class RevenueScheduleEntry(Base):
    __tablename__ = "revenue_schedule_entries"
    __table_args__ = (
        UniqueConstraint(
            "invoice_id",
            "period_start",
            name="uq_revenue_schedule_invoice_period",
        ),
        CheckConstraint(
            "recognized_minor >= 0",
            name="ck_revenue_schedule_recognized_non_negative",
        ),
        CheckConstraint(
            "deferred_minor >= 0",
            name="ck_revenue_schedule_deferred_non_negative",
        ),
        CheckConstraint(
            "total_contract_minor >= 0",
            name="ck_revenue_schedule_total_non_negative",
        ),
        Index(
            "ix_revenue_schedule_customer_period",
            "customer_id",
            "period_start",
        ),
        Index("ix_revenue_schedule_period", "period_start"),
        # Declared in migration 0040; listed here so ``alembic check`` sees
        # the model and the migrated schema as identical.
        Index("ix_revenue_schedule_entries_invoice_id", "invoice_id"),
        Index("ix_revenue_schedule_entries_subscription_id", "subscription_id"),
        Index("ix_revenue_schedule_entries_customer_id", "customer_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=False
    )
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="RESTRICT"), nullable=False
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    # One calendar month of the invoice's service window.
    period_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    total_contract_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    recognized_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Contract balance still deferred after this month's recognition.
    deferred_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RevenueScheduleAdjustment(Base):
    """One prospective schedule adjustment per refund allocation (Sprint 4).

    A refund reduces the contract value. Entries whose month has already
    started stay recognized unless the refund exceeds the unrecognized
    balance, in which case the most recent recognized months absorb the
    excess (a contra-revenue reduction). Every adjustment records the before
    and after figures so any schedule row can be explained after the fact.
    """

    __tablename__ = "revenue_schedule_adjustments"
    __table_args__ = (
        UniqueConstraint("refund_id", name="uq_revenue_adjustment_refund"),
        CheckConstraint(
            "amount_minor > 0", name="ck_revenue_adjustment_amount_positive"
        ),
        CheckConstraint(
            "total_after_minor >= 0 AND deferred_after_minor >= 0",
            name="ck_revenue_adjustment_non_negative",
        ),
        Index("ix_revenue_adjustments_invoice", "invoice_id", "adjusted_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=False
    )
    refund_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("refunds.id", ondelete="RESTRICT"), nullable=False
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_before_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_after_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    recognized_before_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    recognized_after_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    deferred_before_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    deferred_after_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Portion of the refund that had to reduce already-recognized revenue
    # because the unrecognized (deferred) balance was not large enough.
    recognized_reduction_minor: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    adjusted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
