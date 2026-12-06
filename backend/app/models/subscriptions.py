"""Subscription model: the recurring agreement billing acts upon."""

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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SubscriptionStatus(enum.StrEnum):
    trialing = "trialing"
    active = "active"
    past_due = "past_due"
    paused = "paused"
    canceled = "canceled"
    expired = "expired"


# Statuses that mean "this customer currently holds this plan". One customer
# may never hold two live subscriptions on the same plan (Phase 48 guard).
LIVE_STATUSES = (
    SubscriptionStatus.trialing,
    SubscriptionStatus.active,
    SubscriptionStatus.past_due,
    SubscriptionStatus.paused,
)


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        # The Python state machine is the first line of defence; this CHECK
        # makes the database reject an invalid state even after a manual edit
        # or a future bug bypasses the service layer.
        CheckConstraint(
            "status IN ('trialing', 'active', 'past_due', 'paused', "
            "'canceled', 'expired')",
            name="ck_subscriptions_status",
        ),
        # Redundant with the primary key, but a composite foreign key needs a
        # unique constraint covering exactly these columns. ``usage_events``
        # uses it to guarantee a usage row's customer matches its subscription
        # (Phase 63) instead of trusting the service layer alone.
        UniqueConstraint("id", "customer_id", name="uq_subscriptions_id_customer"),
        Index("ix_subscriptions_customer_created", "customer_id", "created_at"),
        Index(
            "ix_subscriptions_active_period_end",
            "current_period_end",
            postgresql_where=text("status = 'active'"),
        ),
        # Zero plan overlapping: a customer cannot hold two live
        # subscriptions on the same plan, whether created by staff, quote
        # acceptance or a self-service flow. Cancel/expire the first one
        # (or change its plan) before starting another. The service layer
        # returns a clean 409; this index is the race-proof backstop.
        Index(
            "uq_subscriptions_customer_plan_live",
            "customer_id",
            "plan_id",
            unique=True,
            postgresql_where=text(
                "status IN ('trialing', 'active', 'past_due', 'paused')"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"), index=True, nullable=False
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plans.id"), nullable=False)
    price_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prices.id"), nullable=False)
    tax_rate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tax_rates.id"), index=True, nullable=True
    )
    discount_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("discounts.id"), index=True, nullable=True
    )
    quote_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("quotes.id"), index=True, nullable=True
    )
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    # Snapshot of the price at subscription start; billing uses this value.
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)

    status: Mapped[SubscriptionStatus] = mapped_column(
        Enum(SubscriptionStatus, native_enum=False, length=20,
             values_callable=lambda e: [m.value for m in e]),
        default=SubscriptionStatus.trialing, index=True, nullable=False,
    )

    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    current_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # First instant of metered usage not yet billed (Phase 73). Usage on
    # ``[usage_period_start, current_period_end)`` is billed in arrears when
    # the period closes. A plan change closes the old-plan segment early, so
    # each segment is priced under the plan that actually governed it. It is
    # nullable only for rows that predate the cursor; the migration backfills
    # them and every new subscription sets it.
    usage_period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    canceled_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Scheduled cancellation (Phase 56): the customer keeps service until the
    # end of the period already paid for. The billing cycle finalizes the
    # status at ``trial_ends_at``/``current_period_end`` and issues no renewal.
    cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
