"""Schemas for customer-configured outbound webhooks."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models.webhooks import WebhookDeliveryStatus


class WebhookEndpointCreate(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    description: str | None = Field(default=None, max_length=255)
    events: list[str] = Field(min_length=1, max_length=20)


class WebhookEndpointUpdate(BaseModel):
    url: str | None = Field(default=None, min_length=8, max_length=2048)
    description: str | None = Field(default=None, max_length=255)
    events: list[str] | None = Field(default=None, min_length=1, max_length=20)
    is_active: bool | None = None


class WebhookEndpointOut(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    customer_id: uuid.UUID
    url: str
    description: str | None
    events: list[str]
    is_active: bool
    created_at: datetime
    updated_at: datetime


class WebhookEndpointCreatedOut(WebhookEndpointOut):
    """Returned once: the signing secret is never readable again."""

    secret: str


class WebhookDeliveryOut(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    endpoint_id: uuid.UUID
    event_type: str
    status: WebhookDeliveryStatus
    attempts: int
    response_status: int | None
    last_error: str | None
    available_at: datetime
    delivered_at: datetime | None
    created_at: datetime
