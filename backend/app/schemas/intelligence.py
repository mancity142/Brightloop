"""Schemas for the Billing Intelligence endpoints (Phase 62).

The three features return plain, fully-typed structures so the admin UI and
the OpenAPI document stay honest about what a flag or projection contains.
"""

from __future__ import annotations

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


class ForecastBasisOut(BaseModel):
    billable_subscriptions: int
    scheduled_cancellations: int
    past_due_invoices: int
    recovery_window_days: int
    method: str


class ForecastReportOut(BaseModel):
    as_of: datetime
    horizons: list[ForecastHorizonOut]
    current_mrr_by_currency: list[AmountOut]
    dunning_recovery_rates: dict[str, float]
    basis: ForecastBasisOut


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
