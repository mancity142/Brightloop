"""Invoice routes: list/get (staff/admin + owning customer), void (staff)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.db import get_db
from app.core.errors import ConflictError
from app.core.pagination import encode_cursor
from app.models.invoices import Invoice, InvoiceStatus
from app.models.user import User, UserRole
from app.schemas.invoices import InvoiceOut
from app.services.billing_engine import InvoiceService
from app.services.invoice_pdf import render_invoice_pdf

router = APIRouter(prefix="/invoices", tags=["invoices"])

_write_staff = Depends(require_roles(UserRole.admin, UserRole.staff))


@router.get("", response_model=list[InvoiceOut])
def list_invoices(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
    customer_id: uuid.UUID | None = None,
    subscription_id: uuid.UUID | None = None,
    invoice_status: Annotated[InvoiceStatus | None, Query()] = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    cursor: str | None = None,
) -> list[Invoice]:
    rows = InvoiceService(session).list_invoices(
        actor=actor,
        customer_id=customer_id,
        subscription_id=subscription_id,
        status=invoice_status,
        limit=limit,
        offset=offset,
        start_date=start_date,
        end_date=end_date,
        cursor=cursor,
    )
    if len(rows) == limit:
        response.headers["X-Next-Cursor"] = encode_cursor(
            rows[-1].issued_at, rows[-1].id
        )
    return rows


@router.get("/{invoice_id}", response_model=InvoiceOut)
def get_invoice(
    invoice_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Invoice:
    return InvoiceService(session).get_invoice(invoice_id, actor=actor)


@router.get("/{invoice_id}/pdf", summary="Download the issued invoice PDF")
def get_invoice_pdf(
    invoice_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Response:
    """Render the immutable snapshot; staff/admin or the owning customer.

    Invoices issued before the snapshot migration have no snapshot and are
    explicitly unavailable (a 409) rather than rendered from mutable data.
    """
    invoice = InvoiceService(session).get_invoice(invoice_id, actor=actor)
    if invoice.billing_snapshot is None:
        raise ConflictError(
            "This invoice predates immutable snapshots; no PDF is available."
        )
    content = render_invoice_pdf(invoice.billing_snapshot)
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{invoice.number}.pdf"',
            "Cache-Control": "private, max-age=0, must-revalidate",
        },
    )


@router.post("/{invoice_id}/send", response_model=InvoiceOut)
def send_invoice(
    invoice_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_staff],
) -> Invoice:
    """Queue the invoice email (with PDF) from its immutable snapshot."""
    return InvoiceService(session).send(invoice_id, actor=actor)


@router.post("/{invoice_id}/void", response_model=InvoiceOut)
def void_invoice(
    invoice_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_staff],
) -> Invoice:
    return InvoiceService(session).void(invoice_id)
