"""Churn risk snapshots: one explainable score per customer per UTC day (Phase 64).

The score is rule-based today, but the *snapshots* are the durable asset: a
time-ordered history of "what we believed about this customer" is exactly the
training set a later supervised model needs. A model trained only on invoices
learns the billing outcome, not the state that preceded it (DECISIONS-071).

Rows are append-only by day, not by event:

- ``(customer_id, snapshot_date)`` is unique, so re-running the daily job is a
  no-op unless an operator explicitly forces a refresh.
- ``score`` is capped 0-100 by a CHECK; ``tier`` mirrors
  :class:`app.services.churn_service.ChurnTier`.
- ``factors`` holds the per-signal contributions as JSONB, so a score is always
  explainable after the fact even if the scoring rules change. The snapshot is
  what was believed that day - never recomputed from today's rules.

No personal data beyond the customer link lives here; erasure deletes the
snapshots rather than retaining them (they are profiling data, not a financial
record with a retention duty).
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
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
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ChurnTier(enum.StrEnum):
    low = "low"
    watch = "watch"
    at_risk = "at_risk"
    critical = "critical"


class ChurnRiskSnapshot(Base):
    __tablename__ = "churn_risk_snapshots"
    __table_args__ = (
        CheckConstraint(
            "score >= 0 AND score <= 100", name="ck_churn_risk_score_range"
        ),
        CheckConstraint(
            "tier IN ('low', 'watch', 'at_risk', 'critical')",
            name="ck_churn_risk_tier",
        ),
        UniqueConstraint(
            "customer_id", "snapshot_date", name="uq_churn_risk_customer_day"
        ),
        # "Who was at risk on a given day" is the dashboard/alert query.
        Index("ix_churn_risk_date_tier", "snapshot_date", "tier"),
        # One customer's history, newest first.
        Index("ix_churn_risk_customer_date", "customer_id", "snapshot_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Derived operational data: if a user row is ever hard-deleted the snapshot
    # goes with it. Erasure anonymizes in place, and deletes these explicitly.
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    tier: Mapped[ChurnTier] = mapped_column(
        Enum(
            ChurnTier,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
    )
    # List of ``{code, label, points, detail}`` objects, in contribution order.
    factors: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    # One deterministic next step for the account owner.
    action: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
