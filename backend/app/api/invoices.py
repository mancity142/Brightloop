"""Invoice routes: list/get (staff/admin + owning customer), void (staff)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.db import get_db
from app.models.invoices import Invoice, InvoiceStatus
from app.models.user import User, UserRole
from app.schemas.invoices import InvoiceOut
from app.services.billing_engine import InvoiceService

router = APIRouter(prefix="/invoices", tags=["invoices"])

_write_staff = Depends(require_roles(UserRole.admin, UserRole.staff))


@router.get("", response_model=list[InvoiceOut])
def list_invoices(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    customer_id: uuid.UUID | None = None,
    subscription_id: uuid.UUID | None = None,
    invoice_status: Annotated[InvoiceStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Invoice]:
    return InvoiceService(session).list_invoices(
        actor=actor,
        customer_id=customer_id,
        subscription_id=subscription_id,
        status=invoice_status,
        limit=limit,
        offset=offset,
    )


@router.get("/{invoice_id}", response_model=InvoiceOut)
def get_invoice(
    invoice_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Invoice:
    return InvoiceService(session).get_invoice(invoice_id, actor=actor)


@router.post("/{invoice_id}/void", response_model=InvoiceOut)
def void_invoice(
    invoice_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_staff],
) -> Invoice:
    return InvoiceService(session).void(invoice_id)
