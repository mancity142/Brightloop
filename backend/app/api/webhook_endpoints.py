"""Customer webhook endpoint routes and delivery inspection."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.db import get_db
from app.models.user import User
from app.models.webhooks import WebhookDelivery
from app.schemas.webhooks import (
    WebhookDeliveryOut,
    WebhookEndpointCreate,
    WebhookEndpointCreatedOut,
    WebhookEndpointOut,
    WebhookEndpointUpdate,
)
from app.services.webhooks import WebhookService

router = APIRouter(prefix="/webhook-endpoints", tags=["webhooks"])


def _created_out(endpoint, secret: str) -> WebhookEndpointCreatedOut:
    base = WebhookEndpointOut.model_validate(endpoint)
    return WebhookEndpointCreatedOut(**base.model_dump(), secret=secret)


def _delivery_out(delivery: WebhookDelivery, event_type: str) -> WebhookDeliveryOut:
    return WebhookDeliveryOut(
        id=delivery.id,
        event_id=delivery.event_id,
        endpoint_id=delivery.endpoint_id,
        event_type=event_type,
        status=delivery.status,
        attempts=delivery.attempts,
        response_status=delivery.response_status,
        last_error=delivery.last_error,
        available_at=delivery.available_at,
        delivered_at=delivery.delivered_at,
        created_at=delivery.created_at,
    )


@router.post("", status_code=status.HTTP_201_CREATED, response_model=WebhookEndpointCreatedOut)
def create_endpoint(
    payload: WebhookEndpointCreate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    customer_id: uuid.UUID | None = None,
) -> WebhookEndpointCreatedOut:
    """Create an endpoint; the signing secret is shown exactly once."""
    endpoint, secret = WebhookService(session).create_endpoint(
        actor=actor,
        customer_id=customer_id,
        url=payload.url,
        description=payload.description,
        events=payload.events,
    )
    return _created_out(endpoint, secret)


@router.get("", response_model=list[WebhookEndpointOut])
def list_endpoints(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    customer_id: uuid.UUID | None = None,
) -> list[WebhookEndpointOut]:
    endpoints = WebhookService(session).list_endpoints(actor=actor, customer_id=customer_id)
    return [WebhookEndpointOut.model_validate(endpoint) for endpoint in endpoints]


# Static path before the dynamic endpoint id.
@router.post(
    "/deliveries/{delivery_id}/replay", response_model=WebhookDeliveryOut
)
def replay_delivery(
    delivery_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> WebhookDeliveryOut:
    delivery, event_type = WebhookService(session).replay_delivery(
        delivery_id, actor=actor
    )
    return _delivery_out(delivery, event_type)


@router.get("/{endpoint_id}", response_model=WebhookEndpointOut)
def get_endpoint(
    endpoint_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> WebhookEndpointOut:
    endpoint = WebhookService(session).get_endpoint(endpoint_id, actor=actor)
    return WebhookEndpointOut.model_validate(endpoint)


@router.patch("/{endpoint_id}", response_model=WebhookEndpointOut)
def update_endpoint(
    endpoint_id: uuid.UUID,
    payload: WebhookEndpointUpdate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> WebhookEndpointOut:
    endpoint = WebhookService(session).update_endpoint(
        endpoint_id, actor=actor, **payload.model_dump(exclude_unset=True)
    )
    return WebhookEndpointOut.model_validate(endpoint)


@router.delete("/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_endpoint(
    endpoint_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Response:
    WebhookService(session).delete_endpoint(endpoint_id, actor=actor)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{endpoint_id}/rotate-secret", response_model=WebhookEndpointCreatedOut
)
def rotate_secret(
    endpoint_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> WebhookEndpointCreatedOut:
    endpoint = WebhookService(session).get_endpoint(endpoint_id, actor=actor)
    secret = WebhookService(session).rotate_secret(endpoint_id, actor=actor)
    return _created_out(endpoint, secret)


@router.get("/{endpoint_id}/deliveries", response_model=list[WebhookDeliveryOut])
def list_deliveries(
    endpoint_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[WebhookDeliveryOut]:
    rows = WebhookService(session).list_deliveries(
        endpoint_id, actor=actor, limit=limit
    )
    return [_delivery_out(delivery, event_type) for delivery, event_type in rows]
