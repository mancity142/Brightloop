"""API schemas for the dunning ladder audit trail (Phase 27)."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.dunning import DunningKind


class DunningAttemptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    invoice_id: uuid.UUID
    customer_id: uuid.UUID
    attempt_number: int
    kind: DunningKind
    email_queued: bool
    created_at: datetime
