"""Schemas for Alertmanager webhook ingestion and the admin alert log."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AlertmanagerAlert(BaseModel):
    """One alert inside an Alertmanager webhook v4 notification."""

    status: Literal["firing", "resolved"]
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: datetime
    # Alertmanager sends Go's zero time (0001-01-01T00:00:00Z) for active
    # alerts; the service stores that as NULL.
    endsAt: datetime | None = None
    generatorURL: str | None = None
    fingerprint: str | None = None


class AlertmanagerWebhook(BaseModel):
    """Alertmanager webhook payload (version 4).

    Only the fields the platform uses are required; Alertmanager's extra
    envelope fields (``groupLabels``, ``commonLabels``, ``externalURL``,
    ``truncatedAlerts``, ...) are ignored by Pydantic's default extra policy.
    """

    version: str | None = None
    receiver: str = "alertmanager"
    status: Literal["firing", "resolved"] | None = None
    groupKey: str | None = None
    alerts: list[AlertmanagerAlert] = Field(min_length=1, max_length=1000)


class AlertIngestOut(BaseModel):
    received: int
    ingested: int
    duplicates: int


class AlertEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    receiver: str
    status: str
    alertname: str
    severity: str | None
    fingerprint: str
    starts_at: datetime
    ends_at: datetime | None
    group_key: str | None
    labels: dict[str, str]
    annotations: dict[str, str]
    generator_url: str | None
    received_at: datetime


class AlertListOut(BaseModel):
    items: list[AlertEventOut]
    total: int
    limit: int
    offset: int
    # Whether an outbound paging webhook is configured. Never exposes the URL
    # or signing secret.
    paging_enabled: bool = False
