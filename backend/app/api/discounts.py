"""Discount routes (admin writes, staff+admin reads)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.models.discounts import Discount
from app.models.user import UserRole
from app.schemas.discounts import DiscountCreate, DiscountOut, DiscountUpdate
from app.services.discount_service import DiscountService

router = APIRouter(prefix="/discounts", tags=["discounts"])

_write_admin = Depends(require_roles(UserRole.admin))
_read_staff = Depends(require_roles(UserRole.admin, UserRole.staff))


@router.post("", status_code=status.HTTP_201_CREATED, response_model=DiscountOut)
def create_discount(
    payload: DiscountCreate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[object, _write_admin],
) -> Discount:
    return DiscountService(session).create(
        actor=actor,  # type: ignore[arg-type]
        code=payload.code,
        name=payload.name,
        type=payload.type,
        value=payload.value,
        currency=payload.currency,
        duration=payload.duration,
        max_redemptions=payload.max_redemptions,
        expires_at=payload.expires_at,
    )


@router.get("", response_model=list[DiscountOut])
def list_discounts(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, _read_staff],
) -> list[Discount]:
    return DiscountService(session).list()


@router.get("/{discount_id}", response_model=DiscountOut)
def get_discount(
    discount_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, _read_staff],
) -> Discount:
    return DiscountService(session).get(discount_id)


@router.patch("/{discount_id}", response_model=DiscountOut)
def update_discount(
    discount_id: uuid.UUID,
    payload: DiscountUpdate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[object, _write_admin],
) -> Discount:
    return DiscountService(session).update(
        discount_id,
        actor=actor,  # type: ignore[arg-type]
        **payload.model_dump(exclude_unset=True),
    )
