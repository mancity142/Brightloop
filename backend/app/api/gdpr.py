"""GDPR/DPDP data-subject routes (Stage D Phase 28).

- ``GET  /me/export``          - the authenticated user's own data (JSON download).
- ``POST /me/erasure``         - self-service anonymization (customers).
- ``GET  /admin/users/{id}/export``  - admin handles an access request.
- ``POST /admin/users/{id}/erasure`` - admin handles an erasure request.
"""

from __future__ import annotations

import json
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.db import get_db
from app.core.session_revocation import get_revocation_store
from app.models.user import User, UserRole
from app.services.gdpr import erase_customer, export_customer_data

router = APIRouter(tags=["gdpr"])

EXPORT_FILENAME = "brightloop-personal-data.json"


def _export_response(data: dict[str, Any]) -> Response:
    return Response(
        content=json.dumps(data, indent=2, default=str) + "\n",
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{EXPORT_FILENAME}"'},
    )


@router.get("/me/export")
def export_my_data(
    actor: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> Response:
    """Download everything stored about the authenticated user."""
    return _export_response(export_customer_data(session, actor))


@router.post("/me/erasure")
def erase_my_data(
    actor: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    """Anonymize the authenticated account (data-subject erasure)."""
    return erase_customer(session, actor, revocation_store=get_revocation_store())


@router.get("/admin/users/{user_id}/export")
def admin_export_user(
    user_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
) -> Response:
    """Admin-handled data access request for any user."""
    target = session.get(User, user_id)
    if target is None:
        from app.core.errors import NotFoundError

        raise NotFoundError("User not found.")
    return _export_response(export_customer_data(session, target))


@router.post("/admin/users/{user_id}/erasure")
def admin_erase_user(
    user_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
) -> dict[str, Any]:
    """Admin-handled erasure request for any non-admin user."""
    target = session.get(User, user_id)
    if target is None:
        from app.core.errors import NotFoundError

        raise NotFoundError("User not found.")
    return erase_customer(session, target, revocation_store=get_revocation_store())
