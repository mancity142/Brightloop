"""Persisted churn-evaluation runs and human promotion reviews (Phase 70).

Phase 69 evaluated a snapshot model against the Phase 64 rule on demand but
threw the result away. That made the gate impossible to operate: no one could
see what was evaluated yesterday, and no one could record the decision that
followed. These rows fix that without changing the live score.

- A run is an immutable snapshot of one evaluation report. The full report is
  stored as JSONB so a later reader sees exactly what was measured, even if the
  evaluation code changes. A few headline columns are denormalised for listing
  and alerting.
- A review is an append-only human decision on a run: ``promote``, ``hold`` or
  ``reject``. One review per run; the unique constraint makes a decision
  terminal, so a second reviewer cannot silently overwrite the first.
- A review never changes what is served. ``served`` is stored false and the
  promotion is a recorded recommendation; wiring a model into scoring remains a
  separate, reviewed code change (DECISIONS-071, DECISIONS-078).

Neither table is in ``AUDITED_TABLES``: the run is its own measurement record
and the review row is its own decision record, the same reasoning as the
copilot proposal table in Phase 67.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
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


class ChurnPromotionDecision(enum.StrEnum):
    promote = "promote"
    hold = "hold"
    reject = "reject"


class ChurnEvaluationRun(Base):
    __tablename__ = "churn_evaluation_runs"
    __table_args__ = (
        CheckConstraint(
            "train_samples >= 0 AND test_samples >= 0",
            name="ck_churn_eval_run_samples",
        ),
        CheckConstraint(
            "k >= 0", name="ck_churn_eval_run_k"
        ),
        Index("ix_churn_eval_runs_created", "created_at"),
        Index(
            "ix_churn_eval_runs_promotion",
            "promotion_recommended",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    train_days: Mapped[int] = mapped_column(Integer, nullable=False)
    test_days: Mapped[int] = mapped_column(Integer, nullable=False)
    horizon_days: Mapped[int] = mapped_column(Integer, nullable=False)
    train_window_start: Mapped[date] = mapped_column(Date, nullable=False)
    train_window_end: Mapped[date] = mapped_column(Date, nullable=False)
    test_window_start: Mapped[date] = mapped_column(Date, nullable=False)
    test_window_end: Mapped[date] = mapped_column(Date, nullable=False)
    train_samples: Mapped[int] = mapped_column(Integer, nullable=False)
    test_samples: Mapped[int] = mapped_column(Integer, nullable=False)
    train_churned: Mapped[int] = mapped_column(Integer, nullable=False)
    test_churned: Mapped[int] = mapped_column(Integer, nullable=False)
    insufficient_data: Mapped[bool] = mapped_column(Boolean, nullable=False)
    k: Mapped[int] = mapped_column(Integer, nullable=False)
    baseline_precision_at_k: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    model_precision_at_k: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    precision_at_k_improvement: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    promotion_recommended: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Always false today. Stored explicitly so a reader cannot mistake a
    # promotion review for a deployment.
    served: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    coverage: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    drift: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    # The full report exactly as returned by the evaluation, for later audit.
    report: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ChurnPromotionReview(Base):
    __tablename__ = "churn_promotion_reviews"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('promote', 'hold', 'reject')",
            name="ck_churn_promotion_decision",
        ),
        UniqueConstraint("run_id", name="uq_churn_promotion_review_run"),
        Index("ix_churn_promotion_reviews_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("churn_evaluation_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    decision: Mapped[ChurnPromotionDecision] = mapped_column(
        Enum(
            ChurnPromotionDecision,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
    )
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    reviewer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
