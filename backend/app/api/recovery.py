"""Decline recovery report (Phase 65).

Read-only and staff-accessible. It answers "does the retry policy recover
money?" from committed payments, grouped by decline class and code. The
dunning comparison is explicitly observational; see ``services/recovery.py``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.models.user import UserRole
from app.schemas.recovery import DeclineRecoveryOut
from app.services.recovery import RecoveryService

router = APIRouter(prefix="/admin", tags=["declines"])

_STAFF = require_roles(UserRole.admin, UserRole.staff)


@router.get("/payments/decline-recovery", response_model=DeclineRecoveryOut)
def decline_recovery(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_STAFF)],
    window_days: Annotated[int, Query(ge=1, le=365)] = 30,
    recovery_window_days: Annotated[int, Query(ge=1, le=180)] = 30,
    top_codes: Annotated[int, Query(ge=1, le=50)] = 10,
) -> dict[str, object]:
    return RecoveryService(session).report(
        window_days=window_days,
        recovery_window_days=recovery_window_days,
        top_codes=top_codes,
    ).as_dict()
