"""Admin user management: staff/customer creation and listing (admin-only)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.models.dunning import DunningAttempt
from app.models.user import User, UserRole
from app.schemas.auth import CreateUserRequest, UserOut
from app.schemas.customer360 import CustomerOverviewOut
from app.schemas.dunning import DunningAttemptOut
from app.services.auth_service import AuthService
from app.services.billing_engine import run_billing_cycle
from app.services.customer360_service import Customer360Service
from app.services.dunning import run_dunning_ladder
from app.services.webhooks import deliver_due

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


@router.post("/webhooks/deliver")
def deliver_webhooks(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
) -> dict[str, int]:
    """Attempt due outbound webhook deliveries now (ops tooling)."""
    return deliver_due(session)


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


@router.get("/customers/{customer_id}/overview", response_model=CustomerOverviewOut)
def customer_overview(
    customer_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
) -> CustomerOverviewOut:
    """Customer 360: subscriptions, invoices, payments, refunds and totals.

    Admin-only: it aggregates a customer's whole financial history, which
    is more than the staff-facing billing screens expose.
    """
    return Customer360Service(session).overview(customer_id)


@router.get("/users", response_model=list[UserOut])
def list_users(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(require_roles(UserRole.admin))],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    q: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
) -> list[User]:
    """List users, optionally filtered by an email/full-name substring.

    The ``q`` filter (Stage E Phase 32) exists because a seeded database
    holds thousands of users: without it the admin Users UI could never
    reach beyond the oldest 100 accounts.
    """
    stmt = select(User).order_by(User.created_at)
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(or_(User.email.ilike(pattern), User.full_name.ilike(pattern)))
    result = session.scalars(stmt.limit(limit).offset(offset))
    return list(result)
