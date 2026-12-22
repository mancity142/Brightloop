"""Schemas for churn risk (Phase 64).

A score is only useful if a human can see why it exists, so the factor list is
part of the contract, not a debug field. ``tier`` stays a string here rather
than the ORM enum: the API is a stable surface and should not leak a Python
class name into the wire format.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class ChurnFactorOut(BaseModel):
    code: str
    label: str
    points: int
    detail: str


class ChurnModelScoreOut(BaseModel):
    """Advisory probability from the active, human-promoted model artifact."""

    version: str
    probability: float


class ChurnRiskOut(BaseModel):
    customer_id: uuid.UUID
    customer_email: str
    score: int
    tier: str
    factors: list[ChurnFactorOut]
    action: str
    # Null while no model artifact is active; the rule score is always present.
    model: ChurnModelScoreOut | None = None


class ChurnRiskReportOut(BaseModel):
    as_of: datetime
    scored_customers: int
    counts: dict[str, int]
    risks: list[ChurnRiskOut]


class ChurnSnapshotOut(BaseModel):
    as_of: datetime
    written: int
    skipped: bool
    predictions_logged: int = 0


class ChurnHistoryItemOut(BaseModel):
    snapshot_date: date
    score: int
    tier: str
    factors: list[ChurnFactorOut]
    action: str


class CustomerChurnRiskOut(BaseModel):
    customer_id: uuid.UUID
    customer_email: str
    as_of: datetime
    # ``None`` when the customer exists but holds no live subscription: there
    # is no relationship left to churn from, which is different from "low".
    current: ChurnRiskOut | None
    history: list[ChurnHistoryItemOut]


class ChurnRankingOut(BaseModel):
    precision_at_k: float | None
    churned_in_top_k: int | None


class ChurnTrainingMetricsOut(BaseModel):
    roc_auc: float | None = None
    brier_score: float | None = None
    average_predicted_probability: float | None = None
    train_churn_rate: float | None = None
    test_churn_rate: float | None = None
    holdout_roc_auc: float | None = None
    holdout_brier_score: float | None = None


class ChurnModelDetailsOut(BaseModel):
    coefficients: dict[str, float]
    intercept: float
    train_churn_rate: float
    features: list[str]
    # Sprint 4: the exact scaler/weights and reference distribution needed to
    # serve and monitor the model. Null on runs persisted before Sprint 4.
    means: list[float] | None = None
    stds: list[float] | None = None
    weights: list[float] | None = None
    bias: float | None = None
    training_metrics: ChurnTrainingMetricsOut | None = None
    score_bin_edges: list[float] | None = None
    score_bin_reference: list[float] | None = None


class ChurnCoverageOut(BaseModel):
    expected_days: int
    snapshot_days: int
    coverage_ratio: float
    # Added in Phase 71. Null on runs persisted before per-customer coverage
    # existed: those reports never measured it, and inventing a value would be
    # dishonest.
    customer_days_expected: int | None = None
    customer_days_present: int | None = None
    customer_coverage_ratio: float | None = None
    customers: int
    latest_snapshot_date: date | None
    warning: bool


class ChurnDriftOut(BaseModel):
    score_mean_train: float | None
    score_mean_test: float | None
    score_mean_delta: float | None
    # Added in Phase 71; null on runs that used the Phase 70 threshold only.
    score_mean_p_value: float | None = None
    score_mean_p_adjusted: float | None = None
    churn_rate_train: float | None
    churn_rate_test: float | None
    churn_rate_delta: float | None
    churn_rate_p_value: float | None = None
    churn_rate_p_adjusted: float | None = None
    p_value_adjustment: str | None = None
    max_tier_share_delta: float
    drift_detected: bool
    method: str | None = None
    warning: str | None


class ChurnEvaluationOut(BaseModel):
    as_of: datetime
    horizon_days: int
    train_days: int
    test_days: int
    train_window_start: date
    train_window_end: date
    test_window_start: date
    test_window_end: date
    train_samples: int
    test_samples: int
    train_churned: int
    test_churned: int
    insufficient_data: bool
    reasons: list[str]
    k: int
    baseline: ChurnRankingOut
    model: ChurnRankingOut
    model_details: ChurnModelDetailsOut | None
    precision_at_k_improvement: float | None
    promotion_recommended: bool
    served: bool
    coverage: ChurnCoverageOut
    drift: ChurnDriftOut
    note: str


class ChurnPromotionReviewOut(BaseModel):
    id: uuid.UUID
    decision: str
    note: str | None
    reviewer_email: str | None
    created_at: datetime
    kind: str = "review"


class ChurnEvaluationRunOut(BaseModel):
    id: uuid.UUID
    as_of: datetime
    train_days: int
    test_days: int
    horizon_days: int
    train_window_start: date
    train_window_end: date
    test_window_start: date
    test_window_end: date
    train_samples: int
    test_samples: int
    train_churned: int
    test_churned: int
    insufficient_data: bool
    reasons: list[str]
    k: int
    baseline_precision_at_k: float | None
    model_precision_at_k: float | None
    precision_at_k_improvement: float | None
    promotion_recommended: bool
    served: bool
    coverage: ChurnCoverageOut
    drift: ChurnDriftOut
    created_by_email: str | None
    created_at: datetime
    review: ChurnPromotionReviewOut | None
    review_history: list[ChurnPromotionReviewOut] = Field(default_factory=list)
    effective_decision: str | None = None


class ChurnEvaluationRunDetailOut(ChurnEvaluationRunOut):
    report: dict


class ChurnPromotionReviewIn(BaseModel):
    decision: Literal["promote", "hold", "reject"]
    note: str | None = Field(default=None, max_length=1000)


class ChurnModelArtifactOut(BaseModel):
    id: uuid.UUID
    version: str
    run_id: uuid.UUID
    algorithm: str
    features: list[str]
    coefficients: dict[str, float]
    means: list[float]
    stds: list[float]
    weights: list[float]
    bias: float | None
    train_churn_rate: float | None
    train_window_start: str | None
    train_window_end: str | None
    test_window_start: str | None
    test_window_end: str | None
    horizon_days: int | None
    score_bin_edges: list[float]
    score_bin_reference: list[float]
    metrics: dict
    active: bool
    created_at: datetime
    activated_at: datetime | None
    deactivated_at: datetime | None


class ChurnFeatureDriftOut(BaseModel):
    feature: str
    reference_mean: float
    reference_std: float
    current_mean: float | None
    delta_std: float | None
    shifted: bool


class ChurnCalibrationOut(BaseModel):
    horizon_days: int | None
    matured_predictions: int
    min_matured: int
    actual_churn_rate: float | None
    mean_predicted_probability: float | None
    calibration_gap: float | None
    brier_score: float | None


class ChurnModelDriftOut(BaseModel):
    as_of: datetime
    model_version: str
    window_days: int
    window_start: str
    window_end: str
    predictions: int
    min_predictions: int
    psi: float | None
    psi_level: str
    predicted_probability_mean: float | None
    train_churn_rate: float | None
    feature_drift: list[ChurnFeatureDriftOut]
    calibration: ChurnCalibrationOut
    drift_detected: bool
    status: str
    method: str
    note: str


class ChurnModelStatusOut(BaseModel):
    active: bool
    model: ChurnModelArtifactOut | None
    drift: ChurnModelDriftOut | None


class ChurnModelDeactivationOut(BaseModel):
    deactivated: bool
    version: str | None
