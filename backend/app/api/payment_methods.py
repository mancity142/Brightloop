"""Saved payment method routes (Sprint 3; Elements config Sprint 4).

Customers manage their own tokenized methods; staff can list or attach for a
customer. No raw card data is accepted anywhere: the request carries the
opaque token the gateway's client-side flow produced. ``GET /config`` tells
the portal whether to render the Stripe Elements card form (publishable key +
secret key configured) or the token-paste fallback; the publishable key is
the only thing it returns and it is non-secret by design.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.db import get_db
from app.models.payments import PaymentMethod
from app.models.user import User
from app.schemas.payment_methods import (
    PaymentMethodAttach,
    PaymentMethodConfigOut,
    PaymentMethodOut,
)
from app.services.payment_methods import PaymentMethodService

router = APIRouter(prefix="/payment-methods", tags=["payment-methods"])


@router.get("/config", response_model=PaymentMethodConfigOut)
def payment_method_config(
    _actor: Annotated[User, Depends(get_current_user)],
) -> PaymentMethodConfigOut:
    """Which attach flow the portal should use (signed-in users only)."""
    settings = get_settings()
    enabled = bool(settings.stripe_publishable_key and settings.stripe_secret_key)
    return PaymentMethodConfigOut(
        stripe_elements_enabled=enabled,
        stripe_publishable_key=settings.stripe_publishable_key if enabled else None,
    )


@router.get("", response_model=list[PaymentMethodOut])
def list_payment_methods(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    customer_id: uuid.UUID | None = None,
    include_removed: bool = False,
) -> list[PaymentMethod]:
    return PaymentMethodService(session).list_methods(
        actor=actor, customer_id=customer_id, include_removed=include_removed
    )


@router.post("", status_code=status.HTTP_201_CREATED, response_model=PaymentMethodOut)
def attach_payment_method(
    payload: PaymentMethodAttach,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> PaymentMethod:
    return PaymentMethodService(session).attach(
        actor=actor,
        customer_id=payload.customer_id,
        gateway=payload.gateway,
        gateway_method_id=payload.gateway_method_id,
        gateway_customer_id=payload.gateway_customer_id,
        brand=payload.brand,
        last4=payload.last4,
        exp_month=payload.exp_month,
        exp_year=payload.exp_year,
        make_default=payload.make_default,
    )


@router.post("/{method_id}/default", response_model=PaymentMethodOut)
def set_default_payment_method(
    method_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> PaymentMethod:
    return PaymentMethodService(session).set_default(method_id, actor=actor)


@router.delete("/{method_id}", response_model=PaymentMethodOut)
def remove_payment_method(
    method_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> PaymentMethod:
    return PaymentMethodService(session).remove(method_id, actor=actor)
