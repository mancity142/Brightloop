"""Schemas for decline recovery (Phase 65)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class RecoveryStatsOut(BaseModel):
    declines: int
    recovered: int
    recovery_rate: float
    median_days_to_recovery: float | None


class ClassRecoveryOut(RecoveryStatsOut):
    decline_class: str
    label: str
    retryable: bool
    next_retry_days: int | None
    recommended_action: str


class CodeRecoveryOut(RecoveryStatsOut):
    code: str
    decline_class: str


class DunningObservedOut(BaseModel):
    after_attempt: RecoveryStatsOut
    no_attempt: RecoveryStatsOut


class HoldoutArmOut(BaseModel):
    invoices: int
    recovered: int
    recovery_rate: float
    median_days_to_recovery: float | None


class HoldoutComparisonOut(BaseModel):
    available: bool
    holdout_percent: int
    assignment: str
    treated: HoldoutArmOut
    control: HoldoutArmOut
    absolute_lift: float | None
    relative_lift: float | None
    p_value: float | None
    significant: bool
    method: str
    note: str


class DeclinePolicyOut(BaseModel):
    decline_class: str
    label: str
    retryable: bool
    next_retry_days: int | None
    recommended_action: str
    customer_guidance: str


class DeclineRecoveryOut(BaseModel):
    as_of: datetime
    window_days: int
    recovery_window_days: int
    policy_version: str
    totals: RecoveryStatsOut
    by_class: list[ClassRecoveryOut]
    by_code: list[CodeRecoveryOut]
    dunning_observed: DunningObservedOut
    holdout: HoldoutComparisonOut
    policies: list[DeclinePolicyOut]
    note: str
