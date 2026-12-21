"""Straight-line revenue recognition schedule (Sprint 3).

ASC 606 / IFRS 15: a prepaid multi-month or annual invoice is cash collected
up front, but revenue is earned over the service period. One row per calendar
month of the invoice's service window records the amount recognized in that
month and the deferred balance remaining after it.

Rows are written once, when the invoice becomes paid, and are immutable. The
sum of ``recognized_minor`` over an invoice always equals its total; the final
row carries the rounding remainder so no minor unit is lost.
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
