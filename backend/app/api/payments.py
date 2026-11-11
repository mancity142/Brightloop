"""Payment routes: list/get, manual records (staff), gateway checkout."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.db import get_db
from app.models.payments import Payment, PaymentStatus
from app.models.user import User, UserRole
from app.schemas.payments import (
    CheckoutRequest,
    CheckoutResponse,
    ManualPaymentCreate,
    PaymentOut,
)
from app.services.payment_service import PaymentService

router = APIRouter(tags=["payments"])


@router.get("/payments", response_model=list[PaymentOut])
def list_payments(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    invoice_id: uuid.UUID | None = None,
    customer_id: uuid.UUID | None = None,
    payment_status: Annotated[PaymentStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Payment]:
    return PaymentService(session).list_payments(
        actor=actor,
        invoice_id=invoice_id,
        customer_id=customer_id,
        status=payment_status,
        limit=limit,
        offset=offset,
    )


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
    payment = service.start_checkout(
        invoice_id, actor=actor, gateway_name=payload.gateway
    )
    return CheckoutResponse(
        payment=payment, checkout_url=session.info.get("checkout_url")
    )
