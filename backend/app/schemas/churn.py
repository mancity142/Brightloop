"""Schemas for churn risk (Phase 64).

A score is only useful if a human can see why it exists, so the factor list is
part of the contract, not a debug field. ``tier`` stays a string here rather
than the ORM enum: the API is a stable surface and should not leak a Python
class name into the wire format.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel


class ChurnFactorOut(BaseModel):
    code: str
    label: str
    points: int
    detail: str


class ChurnRiskOut(BaseModel):
    customer_id: uuid.UUID
    customer_email: str
    score: int
    tier: str
    factors: list[ChurnFactorOut]
    action: str


class ChurnRiskReportOut(BaseModel):
    as_of: datetime
    scored_customers: int
    counts: dict[str, int]
    risks: list[ChurnRiskOut]


class ChurnSnapshotOut(BaseModel):
    as_of: datetime
    written: int
    skipped: bool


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


class ChurnModelDetailsOut(BaseModel):
    coefficients: dict[str, float]
    intercept: float
    train_churn_rate: float
    features: list[str]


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
    note: str
