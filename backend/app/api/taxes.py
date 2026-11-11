"""Tax rate routes (admin writes, staff+admin reads)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.models.catalog import TaxRate
from app.models.user import UserRole
from app.schemas.catalog import TaxRateCreate, TaxRateOut, TaxRateUpdate
from app.services.catalog_service import CatalogService

router = APIRouter(prefix="/taxes", tags=["taxes"])

_write_admin = Depends(require_roles(UserRole.admin))
_read_staff = Depends(require_roles(UserRole.admin, UserRole.staff))


@router.post("", status_code=status.HTTP_201_CREATED, response_model=TaxRateOut)
def create_tax(
    payload: TaxRateCreate,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[TaxRate, _write_admin],
) -> TaxRate:
    return CatalogService(session).create_tax(
        name=payload.name,
        basis_points=payload.basis_points,
        jurisdiction=payload.jurisdiction,
        is_default=payload.is_default,
    )


@router.get("", response_model=list[TaxRateOut])
def list_taxes(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[TaxRate, _read_staff],
) -> list[TaxRate]:
    return CatalogService(session).list_taxes()


@router.get("/{tax_id}", response_model=TaxRateOut)
def get_tax(
    tax_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[TaxRate, _read_staff],
) -> TaxRate:
    return CatalogService(session).get_tax(tax_id)


@router.patch("/{tax_id}", response_model=TaxRateOut)
def update_tax(
    tax_id: uuid.UUID,
    payload: TaxRateUpdate,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[TaxRate, _write_admin],
) -> TaxRate:
    fields = payload.model_dump(exclude_unset=True)
    return CatalogService(session).update_tax(tax_id, **fields)
