"""Admin analytics routes (staff + admin)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.models.user import UserRole
from app.services.analytics_service import AnalyticsService

router = APIRouter(prefix="/admin/analytics", tags=["analytics"])


@router.get("")
def analytics_snapshot(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(require_roles(UserRole.admin, UserRole.staff))],
) -> dict[str, object]:
    return AnalyticsService(session).snapshot()
