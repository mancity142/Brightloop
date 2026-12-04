"""Metered usage charges: the durable link between usage facts and invoices (Phase 68).

One row records that a closed usage window was priced and invoiced. It is the
idempotency key for metered billing: the unique
``(subscription_id, metric_key, period_start, period_end)`` constraint makes a
second billing run for the same window impossible, even if two cycles race.

The row snapshots everything needed to explain the charge later: the metered
total, the free allowance, the billable quantity, the unit price and the
amount. ``usage_prices`` may be archived afterwards; this row does not change.

Charges are only written for a positive billable amount. Usage entirely inside
the free allowance produces no invoice and no row, so there is nothing to
invoice or explain.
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
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class UsageCharge(Base):
    __tablename__ = "usage_charges"
    __table_args__ = (
        UniqueConstraint(
            "subscription_id",
            "metric_key",
            "period_start",
            "period_end",
            name="uq_usage_charges_window",
        ),
        CheckConstraint("quantity > 0", name="ck_usage_charges_quantity_positive"),
        CheckConstraint(
            "included_quantity >= 0",
            name="ck_usage_charges_included_non_negative",
        ),
        CheckConstraint(
            "billable_quantity > 0", name="ck_usage_charges_billable_positive"
        ),
        CheckConstraint(
            "unit_amount_minor > 0", name="ck_usage_charges_unit_positive"
        ),
        CheckConstraint("amount_minor > 0", name="ck_usage_charges_amount_positive"),
        Index("ix_usage_charges_invoice", "invoice_id"),
        Index(
            "ix_usage_charges_subscription_created",
            "subscription_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=False
    )
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="RESTRICT"), nullable=False
    )
    usage_price_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("usage_prices.id", ondelete="RESTRICT"), nullable=False
    )
    metric_key: Mapped[str] = mapped_column(String(100), nullable=False)
    period_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    quantity: Mapped[int] = mapped_column(BigInteger, nullable=False)
    included_quantity: Mapped[int] = mapped_column(BigInteger, nullable=False)
    billable_quantity: Mapped[int] = mapped_column(BigInteger, nullable=False)
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


__all__ = ["UsageCharge"]
