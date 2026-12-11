"""Quote routes: build, send, accept, decline, list.

Accepting a quote creates the subscription in the same transaction.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.db import get_db
from app.models.quotes import Quote, QuoteStatus, QuoteTemplate
from app.models.user import User, UserRole
from app.schemas.billing import (
    QuoteCreate,
    QuoteOut,
    QuoteTemplateCreate,
    QuoteTemplateOut,
)
from app.services.quote_service import QuoteService
from app.services.subscription_service import SubscriptionService

router = APIRouter(prefix="/quotes", tags=["quotes"])

_write_staff = Depends(require_roles(UserRole.admin, UserRole.staff))


@router.post("", status_code=status.HTTP_201_CREATED, response_model=QuoteOut)
def create_quote(
    payload: QuoteCreate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_staff],
) -> Quote:
    return QuoteService(session).create_quote(
        actor=actor,
        customer_id=payload.customer_id,
        plan_id=payload.plan_id,
        price_id=payload.price_id,
        discount_id=payload.discount_id,
        tax_rate_id=payload.tax_rate_id,
        quantity=payload.quantity,
        expires_in_days=payload.expires_in_days,
        notes=payload.notes,
        variant_id=payload.variant_id,
        template_id=payload.template_id,
        payment_terms_days=payload.payment_terms_days,
        line_items=[item.model_dump() for item in payload.line_items],
    )


# -- Quote templates -------------------------------------------------------


@router.get("/templates", response_model=list[QuoteTemplateOut])
def list_quote_templates(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, _write_staff],
) -> list[QuoteTemplate]:
    return QuoteService(session).list_templates()


@router.post(
    "/templates",
    status_code=status.HTTP_201_CREATED,
    response_model=QuoteTemplateOut,
)
def create_quote_template(
    payload: QuoteTemplateCreate,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, _write_staff],
) -> QuoteTemplate:
    return QuoteService(session).create_template(
        name=payload.name,
        description=payload.description,
        default_plan_id=payload.default_plan_id,
        default_validity_days=payload.default_validity_days,
        default_payment_terms_days=payload.default_payment_terms_days,
        is_active=payload.is_active,
        line_items=[item.model_dump() for item in payload.line_items],
    )


@router.get("", response_model=list[QuoteOut])
def list_quotes(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    customer_id: uuid.UUID | None = None,
    quote_status: Annotated[QuoteStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Quote]:
    return QuoteService(session).list_quotes(
        actor=actor,
        customer_id=customer_id,
        status=quote_status,
        limit=limit,
        offset=offset,
    )


@router.get("/{quote_id}", response_model=QuoteOut)
def get_quote(
    quote_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Quote:
    return QuoteService(session).get_quote(quote_id, actor=actor)


@router.post("/{quote_id}/send", response_model=QuoteOut)
def send_quote(
    quote_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_staff],
) -> Quote:
    return QuoteService(session).send_quote(quote_id, actor=actor)


@router.post("/{quote_id}/decline", response_model=QuoteOut)
def decline_quote(
    quote_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Quote:
    return QuoteService(session).decline_quote(quote_id, actor=actor)


@router.post("/{quote_id}/accept", response_model=QuoteOut)
def accept_quote(
    quote_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Quote:
    service_session = session
    quote = QuoteService(service_session).accept_quote(quote_id, actor=actor)
    SubscriptionService(service_session).create_from_quote(actor=actor, quote_id=quote.id)
    return quote
