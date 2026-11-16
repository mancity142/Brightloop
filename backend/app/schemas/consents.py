"""API schemas for the consent ledger (Stage E Phase 36)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.consents import ConsentType


class ConsentEventIn(BaseModel):
    consent_type: ConsentType
    granted: bool
    source: str = Field(default="self_service", min_length=1, max_length=50)


class ConsentStateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    consent_type: str
    granted: bool
    updated_at: datetime | None = None


class ConsentEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Any
    consent_type: str
    granted: bool
    source: str
    created_at: datetime
