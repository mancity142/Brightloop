"""Versioned churn model artifacts and prediction logs (Sprint 4).

Phase 69 fitted a model in-process and Phase 70 made promotion a recorded,
human decision - but there was still no way to *serve* what was promoted.
These two tables close that loop without weakening the deterministic rule:

- ``churn_model_artifacts`` is the model registry. An artifact is created only
  from a persisted evaluation run that met the gate **and** carries an
  effective ``promote`` review decision. It stores everything needed to score
  without the training rows: feature names, standardisation means/stds,
  weights, bias, training metrics and the score-bin reference distribution for
  PSI drift monitoring. At most one artifact is active (partial unique index).
- ``churn_prediction_logs`` records what the active model predicted for each
  customer on each snapshot day, alongside the rule score it sits next to.
  Future labels are derived by joining subscription lifetimes; no label is
  stored here, so the log cannot leak outcomes into serving.

The rule score/tier remains the primary, deterministic output. The model
probability is an advisory column that exists only while an artifact is
active, and deactivating it returns scoring to the rule alone.

Only the artifact table is in ``AUDITED_TABLES``: activation is a state
change worth auditing. Prediction rows are high-volume telemetry, not money
or decisions, and are pruned with the snapshot history.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ChurnModelArtifact(Base):
    __tablename__ = "churn_model_artifacts"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_churn_model_artifact_run"),
        Index(
            "uq_churn_model_artifact_active",
            "active",
            unique=True,
            postgresql_where=text("active"),
        ),
        Index("ix_churn_model_artifacts_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    version: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("churn_evaluation_runs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    algorithm: Mapped[str] = mapped_column(
        String(40), nullable=False, default="logistic_regression_sgd"
    )
    features: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    # Means/stds/weights/bias, training metrics and score-bin reference.
    artifact: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    metrics: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    activated_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deactivated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ChurnPredictionLog(Base):
    __tablename__ = "churn_prediction_logs"
    __table_args__ = (
        UniqueConstraint(
            "customer_id",
            "snapshot_date",
            "model_id",
            name="uq_churn_prediction_customer_day_model",
        ),
        CheckConstraint(
            "rule_score >= 0 AND rule_score <= 100",
            name="ck_churn_prediction_rule_score",
        ),
        CheckConstraint(
            "probability >= 0 AND probability <= 1",
            name="ck_churn_prediction_probability",
        ),
        Index("ix_churn_predictions_model_day", "model_id", "snapshot_date"),
        Index("ix_churn_predictions_customer", "customer_id", "snapshot_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("churn_model_artifacts.id", ondelete="CASCADE"),
        nullable=False,
    )
    model_version: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    rule_score: Mapped[int] = mapped_column(Integer, nullable=False)
    probability: Mapped[float] = mapped_column(Float, nullable=False)
    features: Mapped[list[float]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
