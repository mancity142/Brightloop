"""Schemas for the Billing Intelligence endpoints (Phase 62).

The three features return plain, fully-typed structures so the admin UI and
the OpenAPI document stay honest about what a flag or projection contains.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class AmountOut(BaseModel):
    currency: str
    amount_minor: int


class AnomalyFlagOut(BaseModel):
    kind: str
    severity: str
    subject: str
    observed: float
    expected: float
    detail: str


class AnomalyReportOut(BaseModel):
    as_of: datetime
    lookback_days: int
    flags: list[AnomalyFlagOut]
    counts: dict[str, int]
    total: int


class ForecastHorizonOut(BaseModel):
    days: int
    projected_mrr_by_currency: list[AmountOut]
    scheduled_drops_by_currency: list[AmountOut]
    expected_recovery_by_currency: list[AmountOut]
    # None until plan-change history is long and large enough (Phase 66).
    run_rate_scenario_by_currency: list[AmountOut] | None = None


class PlanChangeWindowOut(BaseModel):
    days: int
    upgrades: int
    downgrades: int
    lateral: int
    net_mrr_delta_by_currency: list[AmountOut]


class PlanChangeRunRateOut(BaseModel):
    available: bool
    reason: str | None
    observed_days: int
    monthly_net_delta_by_currency: list[AmountOut]
    assumption: str


class PlanChangeActivityOut(BaseModel):
    first_change_at: datetime | None
    coverage_days: int
    lookback_days: int
    changes_in_window: int
    windows: list[PlanChangeWindowOut]
    run_rate: PlanChangeRunRateOut


class PlanChangeHistoryBasisOut(BaseModel):
    lookback_days: int
    changes_in_window: int
    run_rate_available: bool


class ForecastBasisOut(BaseModel):
    billable_subscriptions: int
    scheduled_cancellations: int
    past_due_invoices: int
    recovery_window_days: int
    plan_change_history: PlanChangeHistoryBasisOut
    method: str


class ForecastReportOut(BaseModel):
    as_of: datetime
    horizons: list[ForecastHorizonOut]
    current_mrr_by_currency: list[AmountOut]
    dunning_recovery_rates: dict[str, float]
    plan_change_activity: PlanChangeActivityOut
    basis: ForecastBasisOut


class BacktestStepOut(BaseModel):
    step: str
    train_attempts: int
    train_rate: float
    test_attempts: int
    test_recovered: int
    test_rate: float
    absolute_error: float


class ForecastBacktestOut(BaseModel):
    as_of: datetime
    train_days: int
    test_days: int
    recovery_window_days: int
    train_window_start: datetime
    train_window_end: datetime
    test_window_start: datetime
    test_window_end: datetime
    train_attempts: int
    test_attempts: int
    insufficient_data: bool
    reasons: list[str]
    overall_train_rate: float | None
    brier_score: float | None
    baseline_brier_score: float | None
    brier_improvement: float | None
    predicted_recoveries: float | None
    actual_recoveries: int | None
    steps: list[BacktestStepOut]
    note: str


class CopilotQuestionIn(BaseModel):
    question: str = Field(min_length=1, max_length=1_000)


class CopilotToolCallOut(BaseModel):
    tool: str
    arguments: dict[str, Any]
    result: dict[str, Any]


class CopilotAnswerOut(BaseModel):
    answer: str
    provider: str
    tool_calls: list[CopilotToolCallOut]


class CopilotActionProposeIn(BaseModel):
    """A request to prepare, never execute, a whitelisted action."""

    action: str = Field(min_length=1, max_length=40)
    arguments: dict[str, Any] = Field(default_factory=dict)
    ttl_minutes: int = Field(default=15, ge=1, le=60)


class CopilotActionProposalOut(BaseModel):
    """One proposal and its effective status.

    ``status`` is derived: a pending proposal past its TTL is reported as
    ``expired`` while the stored row is left untouched.
    """

    id: uuid.UUID
    action: str
    arguments: dict[str, Any]
    summary: str
    status: str
    proposed_by_id: uuid.UUID
    proposed_by_email: str | None = None
    proposed_at: datetime
    expires_at: datetime
    decided_by_id: uuid.UUID | None = None
    decided_by_email: str | None = None
    decided_at: datetime | None = None
    result: dict[str, Any] | None = None
