"""Reconciliation routes: bank-statement import and inspection (staff/admin)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.models.reconciliation import BankStatement
from app.models.user import User, UserRole
from app.schemas.reconciliation import (
    StatementDetailOut,
    StatementImportRequest,
    StatementOut,
)
from app.services.reconciliation_service import ReconciliationService

router = APIRouter(prefix="/reconciliation", tags=["reconciliation"])


@router.post(
    "/statements",
    status_code=status.HTTP_201_CREATED,
    response_model=StatementDetailOut,
)
def import_statement(
    payload: StatementImportRequest,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(require_roles(UserRole.admin, UserRole.staff))],
) -> StatementDetailOut:
    """Import a bank statement (CSV, camt.053 XML or OFX); matched rows
    become manual payments."""
    service = ReconciliationService(session)
    statement, rows = service.import_statement(
        actor=actor, filename=payload.filename, content=payload.content
    )
    detail = service.statement_summary(statement, rows)
    return StatementDetailOut(
        id=statement.id,
        filename=statement.filename,
        row_count=statement.row_count,
        created_at=statement.created_at,
        rows=rows,
        status_counts=detail["status_counts"],
        recorded_payments_minor=detail["recorded_payments_minor"],
    )


@router.get("/statements", response_model=list[StatementOut])
def list_statements(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(require_roles(UserRole.admin, UserRole.staff))],
) -> list[BankStatement]:
    return ReconciliationService(session).list_statements()


@router.get("/statements/{statement_id}", response_model=StatementDetailOut)
def get_statement(
    statement_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(require_roles(UserRole.admin, UserRole.staff))],
) -> StatementDetailOut:
    service = ReconciliationService(session)
    statement, rows = service.get_statement(statement_id)
    summary = service.statement_summary(statement, rows)
    return StatementDetailOut(
        id=statement.id,
        filename=statement.filename,
        row_count=statement.row_count,
        created_at=statement.created_at,
        rows=rows,
        status_counts=summary["status_counts"],
        recorded_payments_minor=summary["recorded_payments_minor"],
    )
