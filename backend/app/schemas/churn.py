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
