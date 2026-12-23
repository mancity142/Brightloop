"""Alerting routes: Alertmanager webhook receiver and the admin alert log.

- ``POST /api/v1/alerts/webhook`` is Alertmanager-facing: bearer token auth
  (``ALERT_WEBHOOK_TOKEN``), no session cookie, no CSRF origin requirement.
  It records the notification and answers 202; repeated notifications of the
  same active alert are counted as duplicates, not stored twice.
- ``GET /api/v1/admin/alerts`` is the staff/admin read side: newest-first
  alert history with optional status/alerts filters and pagination.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import AuthenticationError, ServiceUnavailableError
from app.core.metrics import increment_counter
from app.models.user import UserRole
from app.schemas.alerts import (
    AlertEventOut,
    AlertIngestOut,
    AlertListOut,
    AlertmanagerWebhook,
)
from app.services.alerts import AlertService, authenticate_bearer

router = APIRouter(prefix="/alerts", tags=["alerts"])
admin_router = APIRouter(prefix="/admin", tags=["alerts"])

_STAFF = require_roles(UserRole.admin, UserRole.staff)


@router.post("/webhook", status_code=202, response_model=AlertIngestOut)
def ingest_alertmanager_webhook(
    payload: AlertmanagerWebhook,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> AlertIngestOut:
    expected = get_settings().alert_webhook_token
    try:
        authenticate_bearer(request.headers.get("authorization"), expected=expected)
    except (AuthenticationError, ServiceUnavailableError) as exc:
        if isinstance(exc, AuthenticationError):
            increment_counter("bl_alert_webhooks_total", result="rejected")
        raise
    result = AlertService(session).ingest(payload)
    if result.duplicates == 0:
        outcome = "ingested"
    elif result.ingested == 0:
        outcome = "duplicate"
    else:
        outcome = "partial"
    increment_counter("bl_alert_webhooks_total", result=outcome)
    return AlertIngestOut(
        received=result.received,
        ingested=result.ingested,
        duplicates=result.duplicates,
    )


@admin_router.get("/alerts", response_model=AlertListOut)
def list_alerts(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_STAFF)],
    status: Annotated[Literal["firing", "resolved"] | None, Query()] = None,
    alertname: Annotated[str | None, Query(max_length=255)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AlertListOut:
    items, total = AlertService.list_events(
        session,
        status=status,
        alertname=alertname,
        limit=limit,
        offset=offset,
    )
    return AlertListOut(
        items=[AlertEventOut.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
        paging_enabled=bool(
            get_settings().alert_paging_webhook_url.strip()
        ),
    )
