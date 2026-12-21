"""Payment routes: list/get, manual records (staff), gateway checkout, refunds."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import ConflictError
from app.core.pagination import encode_cursor
from app.models.payments import Payment, PaymentStatus, Refund
from app.models.user import User, UserRole
from app.schemas.payments import (
    CheckoutRequest,
    CheckoutResponse,
    ManualPaymentCreate,
    PaymentOut,
    RefundCreate,
    RefundOut,
)
from app.services.credit_note_pdf import render_credit_note_pdf
from app.services.payment_service import PaymentService

router = APIRouter(tags=["payments"])


@router.get("/payments", response_model=list[PaymentOut])
def list_payments(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
    invoice_id: uuid.UUID | None = None,
    customer_id: uuid.UUID | None = None,
    payment_status: Annotated[PaymentStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    cursor: str | None = None,
) -> list[Payment]:
    rows = PaymentService(session).list_payments(
        actor=actor,
        invoice_id=invoice_id,
        customer_id=customer_id,
        status=payment_status,
        limit=limit,
        offset=offset,
        cursor=cursor,
    )
    if len(rows) == limit:
        response.headers["X-Next-Cursor"] = encode_cursor(
            rows[-1].created_at, rows[-1].id
        )
    return rows


@router.get("/payments/{payment_id}", response_model=PaymentOut)
def get_payment(
    payment_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Payment:
    return PaymentService(session).get_payment(payment_id, actor=actor)


@router.post(
    "/invoices/{invoice_id}/payments",
    status_code=status.HTTP_201_CREATED,
    response_model=PaymentOut,
)
def record_manual_payment(
    invoice_id: uuid.UUID,
    payload: ManualPaymentCreate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(require_roles(UserRole.admin, UserRole.staff))],
) -> Payment:
    return PaymentService(session).record_manual(
        invoice_id,
        actor=actor,
        amount_minor=payload.amount_minor,
        note=payload.note,
        payment_method=payload.payment_method,
        payment_date=payload.payment_date,
    )


@router.post("/invoices/{invoice_id}/pay", response_model=CheckoutResponse)
def start_checkout(
    invoice_id: uuid.UUID,
    payload: CheckoutRequest,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> CheckoutResponse:
    """Start a gateway checkout; the gateway completes the payment by calling
    the signed webhook (``POST /webhooks/{gateway}``)."""
    service = PaymentService(session)
    gateway_name = payload.gateway or get_settings().gateway_default
    payment = service.start_checkout(
        invoice_id, actor=actor, gateway_name=gateway_name
    )
    return CheckoutResponse(
        payment=payment, checkout_url=session.info.get("checkout_url")
    )


# -- Refunds (DECISIONS-028) --------------------------------------------------


@router.post(
    "/invoices/{invoice_id}/refunds",
    status_code=status.HTTP_201_CREATED,
    response_model=list[RefundOut],
)
def record_refund(
    invoice_id: uuid.UUID,
    payload: RefundCreate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(require_roles(UserRole.admin, UserRole.staff))],
) -> list[Refund]:
    """Record a refund against a paid invoice (allocated FIFO across its
    succeeded payments; each allocation is one credit note)."""
    return PaymentService(session).record_refund(
        invoice_id,
        actor=actor,
        amount_minor=payload.amount_minor,
        reason=payload.reason,
        payment_id=payload.payment_id,
    )


@router.get("/invoices/{invoice_id}/refunds", response_model=list[RefundOut])
def list_invoice_refunds(
    invoice_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Refund]:
    return PaymentService(session).list_refunds(
        actor=actor, invoice_id=invoice_id, customer_id=None, limit=limit, offset=offset
    )


@router.get("/refunds", response_model=list[RefundOut])
def list_refunds(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(require_roles(UserRole.admin, UserRole.staff))],
    invoice_id: uuid.UUID | None = None,
    customer_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Refund]:
    return PaymentService(session).list_refunds(
        actor=actor,
        invoice_id=invoice_id,
        customer_id=customer_id,
        limit=limit,
        offset=offset,
    )


@router.get("/refunds/{refund_id}", response_model=RefundOut)
def get_refund(
    refund_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Refund:
    return PaymentService(session).get_refund(refund_id, actor=actor)


@router.get("/refunds/{refund_id}/credit-note.pdf")
def credit_note_pdf(
    refund_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Response:
    """Deterministic ``CN-000001.pdf`` rendered from the frozen snapshot."""
    refund = PaymentService(session).get_refund(refund_id, actor=actor)
    if refund.billing_snapshot is None:
        raise ConflictError(
            "This credit note predates immutable snapshots; it cannot be rendered."
        )
    content = render_credit_note_pdf(refund.billing_snapshot)
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{refund.number}.pdf"',
            "Cache-Control": "private, max-age=0, must-revalidate",
        },
    )
