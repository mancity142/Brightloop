"""Schemas for plan features and resolved customer entitlements."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field, model_validator

FEATURE_KEY_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"


class PlanFeatureIn(BaseModel):
    feature_key: str = Field(pattern=FEATURE_KEY_PATTERN)
    limit_value: int | None = Field(default=None, ge=0)
    description: str | None = Field(default=None, max_length=255)


class PlanFeaturesReplace(BaseModel):
    """Replace a plan's whole feature set (there is no partial edit)."""

    features: list[PlanFeatureIn] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _unique_keys(self) -> PlanFeaturesReplace:
        seen: set[str] = set()
        for feature in self.features:
            if feature.feature_key in seen:
                raise ValueError(f"Duplicate feature key {feature.feature_key!r}.")
            seen.add(feature.feature_key)
        return self


class PlanFeatureOut(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    plan_id: uuid.UUID
    feature_key: str
    limit_value: int | None
    description: str | None


class EntitlementSourceOut(BaseModel):
    subscription_id: uuid.UUID
    plan_id: uuid.UUID
    status: str


class EntitlementOut(BaseModel):
    feature_key: str
    # ``None`` means unlimited; a number is the granted ceiling.
    limit_value: int | None
    unlimited: bool
    sources: list[EntitlementSourceOut]


class EntitlementsOut(BaseModel):
    customer_id: uuid.UUID
    entitlements: list[EntitlementOut]
    generated_at: datetime
