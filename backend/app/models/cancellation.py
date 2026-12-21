"""Self-serve cancellation feedback and retention outcomes (Sprint 3).

Every cancellation started by a customer records *why* it happened. The row is
written even when the customer completes the cancellation, because a save
attempt that failed is as informative as one that worked. ``save_action``
records what the platform offered and ``applied`` records whether the customer
accepted it (a paused subscription or a retention discount).

No money is moved by this table; it is a behavioural record joined to the
subscription and the customer.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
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


class CancellationReason(enum.StrEnum):
    too_expensive = "too_expensive"
    missing_features = "missing_features"
    switching_competitor = "switching_competitor"
    temporary_pause = "temporary_pause"
    other = "other"


class RetentionSaveAction(enum.StrEnum):
    none = "none"
    pause_one_month = "pause_one_month"
    retention_discount = "retention_discount"


class CancellationFeedback(Base):
    __tablename__ = "cancellation_feedback"
    __table_args__ = (
        CheckConstraint(
            "reason IN ('too_expensive', 'missing_features', "
            "'switching_competitor', 'temporary_pause', 'other')",
            name="ck_cancellation_feedback_reason",
        ),
        CheckConstraint(
            "save_action IN ('none', 'pause_one_month', 'retention_discount')",
            name="ck_cancellation_feedback_save_action",
        ),
        CheckConstraint(
            "offer_percent IS NULL OR (offer_percent >= 0 AND offer_percent <= 100)",
            name="ck_cancellation_feedback_offer_percent",
        ),
        Index(
            "ix_cancellation_feedback_customer_created",
            "customer_id",
            "created_at",
        ),
        Index(
            "ix_cancellation_feedback_reason_created", "reason", "created_at"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="RESTRICT"), nullable=False
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    reason: Mapped[CancellationReason] = mapped_column(
        Enum(
            CancellationReason,
            native_enum=False,
            length=32,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
    )
    feedback: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    save_action: Mapped[RetentionSaveAction] = mapped_column(
        Enum(
            RetentionSaveAction,
            native_enum=False,
            length=32,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=RetentionSaveAction.none,
        server_default="none",
        nullable=False,
    )
    offer_percent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Whether the customer accepted the save action in this flow.
    applied: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    # The customer still wants to cancel after seeing the offer.
    canceled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
