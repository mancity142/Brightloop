"""Subscription plan-change history (Phase 66).

``subscriptions`` holds only the *current* plan, so the moment a customer
upgrades or downgrades, the previous state is gone. The webhook
``subscription.plan_changed`` event is not a substitute: :func:`emit_event`
returns without writing anything when the customer has no active webhook
endpoint, so most plan changes would leave no trace.

This table is the missing history: one immutable row per committed change,
written in the same transaction as the subscription update. It records the
from/to plan, price, unit amount and quantity, the normalised monthly delta,
the proration invoice and the actor. The forecast and a future contraction
model can then see what actually changed, not just where the customer ended up.

Rows are append-only by convention and have no update/delete path. The
``subscriptions`` row remains the audited source of truth; this is derived
history, like the churn snapshots, not a second ledger.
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
    Integer,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class PlanChangeKind(enum.StrEnum):
    upgrade = "upgrade"
    downgrade = "downgrade"
    lateral = "lateral"


class SubscriptionPlanChange(Base):
    __tablename__ = "subscription_plan_changes"
    __table_args__ = (
        CheckConstraint(
            "change_kind IN ('upgrade', 'downgrade', 'lateral')",
            name="ck_plan_changes_kind",
        ),
        Index(
            "ix_plan_changes_subscription_created",
            "subscription_id",
            "created_at",
        ),
        Index("ix_plan_changes_customer_created", "customer_id", "created_at"),
        Index("ix_plan_changes_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("subscriptions.id"), nullable=False
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"), nullable=False
    )
    from_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("plans.id"), nullable=True
    )
    from_price_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("prices.id"), nullable=True
    )
    to_plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("plans.id"), nullable=False
    )
    to_price_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("prices.id"), nullable=False
    )
    from_unit_amount_minor: Mapped[int] = mapped_column(
        BigInteger, nullable=False
    )
    from_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    to_unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    to_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    # Normalised to a monthly amount so a monthly <-> yearly change is
    # comparable and cannot look like a giant upgrade.
    mrr_delta_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    change_kind: Mapped[PlanChangeKind] = mapped_column(
        Enum(
            PlanChangeKind,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
    )
    proration_invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id"), nullable=True
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


__all__ = ["PlanChangeKind", "SubscriptionPlanChange"]
