"""Admin-only audit-log read API (Phase 59).

Cursor pagination is keyset-based on the monotonic ``audit_logs.id``: a
cursor names the last row of the previous page, so inserts that happen while
an operator pages never shift or duplicate rows (unlike OFFSET).
"""

from __future__ import annotations

import base64
import binascii
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.core.errors import ValidationError
from app.models.user import User, UserRole
from app.schemas.audit import AuditLogOut, AuditLogPage
from app.services.audit import AuditService

router = APIRouter(prefix="/admin/audit-logs", tags=["audit"])


def _encode_cursor(log_id: int) -> str:
    raw = json.dumps({"id": log_id}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> int:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
        value = payload["id"]
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError
        return value
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise ValidationError(
            "Invalid cursor.", details={"field": "cursor"}
        ) from None


@router.get("", response_model=AuditLogPage)
def list_audit_logs(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
    entity_type: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    entity_id: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    actor: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    action: Annotated[str | None, Query(min_length=1, max_length=10)] = None,
    source: Annotated[str | None, Query(min_length=1, max_length=20)] = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AuditLogPage:
    """Newest-first audit trail.

    ``actor`` matches either the actor UUID or the actor role, so an operator
    can ask "everything admin@... did" (id) or "everything any admin did"
    (role). ``entity_type`` is the table name (``invoices``, ``payments``,
    ``subscriptions``...); ``entity_id`` is the row's id.
    """
    page = AuditService(session).list(
        entity_type=entity_type,
        entity_id=entity_id,
        actor=actor,
        action=action,
        source=source,
        before_id=_decode_cursor(cursor) if cursor is not None else None,
        limit=limit,
    )
    return AuditLogPage(
        items=[AuditLogOut.model_validate(row) for row in page.items],
        next_cursor=(
            _encode_cursor(page.next_cursor)
            if page.next_cursor is not None
            else None
        ),
    )


@router.get("/{log_id}", response_model=AuditLogOut)
def get_audit_log(
    log_id: int,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
) -> AuditLogOut:
    """One audit row by its monotonic id."""
    return AuditLogOut.model_validate(AuditService(session).get(log_id))
