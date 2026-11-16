"""Admin user management: staff/customer creation and listing (admin-only)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.models.dunning import DunningAttempt
from app.models.user import User, UserRole
from app.schemas.auth import CreateUserRequest, UserOut
from app.schemas.dunning import DunningAttemptOut
from app.services.auth_service import AuthService
from app.services.billing_engine import run_billing_cycle
from app.services.dunning import run_dunning_ladder

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/billing/run")
def run_billing(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
) -> dict[str, object]:
    """Trigger one billing cycle immediately (ops tooling / manual runs)."""
    return run_billing_cycle(session)


@router.post("/dunning/run")
def run_dunning(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
) -> dict[str, object]:
    """Advance the dunning ladder now (ops tooling / manual runs)."""
    return run_dunning_ladder(session)


@router.get("/dunning/attempts", response_model=list[DunningAttemptOut])
def list_dunning_attempts(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
    invoice_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[DunningAttempt]:
    """Audit trail of collection steps, newest first."""
    stmt = select(DunningAttempt).order_by(
        DunningAttempt.created_at.desc(), DunningAttempt.attempt_number.desc()
    )
    if invoice_id is not None:
        stmt = stmt.where(DunningAttempt.invoice_id == invoice_id)
    return list(session.scalars(stmt.limit(limit).offset(offset)))


@router.post("/users", status_code=status.HTTP_201_CREATED, response_model=UserOut)
def create_user(
    payload: CreateUserRequest,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
) -> User:
    return AuthService(session).create_user(
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
        role=UserRole(payload.role),
    )


@router.get("/users", response_model=list[UserOut])
def list_users(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[User]:
    result = session.scalars(
        select(User).order_by(User.created_at).limit(limit).offset(offset)
    )
    return list(result)
