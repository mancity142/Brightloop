"""Consent ledger routes (Stage E Phase 36).

- ``GET  /me/consents``            - current consent state for the caller.
- ``POST /me/consents``            - record a grant/withdraw (append-only).
- ``GET  /admin/users/{id}/consents`` - full history for audit (admin).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.db import get_db
from app.core.errors import NotFoundError
from app.models.user import User, UserRole
from app.schemas.consents import ConsentEventIn, ConsentEventOut, ConsentStateOut
from app.services.consents import consent_history, current_consents, record_consent

router = APIRouter(tags=["consents"])


@router.get("/me/consents", response_model=list[ConsentStateOut])
def my_consents(
    actor: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> list[dict[str, Any]]:
    """The caller's current consent state (one entry per consent type)."""
    return current_consents(session, user_id=actor.id)


@router.post("/me/consents", response_model=ConsentStateOut, status_code=201)
def record_my_consent(
    payload: ConsentEventIn,
    actor: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    """Append a consent event; returns the resulting current state."""
    row = record_consent(
        session,
        user_id=actor.id,
        consent_type=payload.consent_type.value,
        granted=payload.granted,
        source=payload.source,
    )
    return {
        "consent_type": row.consent_type.value,
        "granted": row.granted,
        "updated_at": row.created_at,
    }


@router.get("/admin/users/{user_id}/consents", response_model=list[ConsentEventOut])
def admin_consent_history(
    user_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Any]:
    """The full append-only consent history of a user (audit view)."""
    if session.get(User, user_id) is None:
        raise NotFoundError("User not found.")
    return consent_history(session, user_id=user_id)[offset : offset + limit]
