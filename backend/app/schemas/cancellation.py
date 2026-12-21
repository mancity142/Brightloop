"""Pydantic v2 schemas for self-serve cancellation feedback (Sprint 3)."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.cancellation import (
    CancellationReason,
    RetentionSaveAction,
)


class CancellationFeedbackCreate(BaseModel):
    reason: CancellationReason
    feedback: str | None = Field(default=None, max_length=1000)
    # True accepts the platform's configured save offer instead of leaving.
    accept_save_action: bool = False


class CancellationFeedbackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    subscription_id: uuid.UUID
    customer_id: uuid.UUID
    reason: CancellationReason
    feedback: str | None
    save_action: RetentionSaveAction
    offer_percent: int | None
    applied: bool
    canceled: bool
    created_at: datetime
