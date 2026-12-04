"""Product and plan catalog routes (admin writes, staff+admin reads)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.db import get_db
from app.models.catalog import Plan, Price, Product
from app.models.user import User, UserRole
from app.schemas.catalog import (
    AvailablePlanOut,
    PlanCreate,
    PlanOut,
    PlanUpdate,
    PriceCreate,
    PriceOut,
    ProductCreate,
    ProductOut,
    ProductUpdate,
)
from app.services.catalog_service import CatalogService

router = APIRouter(tags=["catalog"])

_write_admin = Depends(require_roles(UserRole.admin))
_read_staff = Depends(require_roles(UserRole.admin, UserRole.staff))


@router.get("/catalog/plans", response_model=list[AvailablePlanOut])
def list_available_plans(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(get_current_user)],
    currency: Annotated[str, Query(min_length=3, max_length=3)] = "INR",
) -> list[AvailablePlanOut]:
    """Customer-safe catalog: active plans with a live price in a currency.

    Used by self-service plan changes so any authenticated user can see
    what they may switch to, without exposing drafts or archived prices.
    """
    return CatalogService(session).list_available_plans(currency=currency)


@router.post("/products", status_code=status.HTTP_201_CREATED, response_model=ProductOut)
def create_product(
    payload: ProductCreate,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[Product, _write_admin],
) -> Product:
    return CatalogService(session).create_product(
        name=payload.name, description=payload.description
    )


@router.get("/products", response_model=list[ProductOut])
def list_products(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[Product, _read_staff],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Product]:
    return CatalogService(session).list_products(limit=limit, offset=offset)


@router.get("/products/{product_id}", response_model=ProductOut)
def get_product(
    product_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[Product, _read_staff],
) -> Product:
    return CatalogService(session).get_product(product_id)


@router.patch("/products/{product_id}", response_model=ProductOut)
def update_product(
    product_id: uuid.UUID,
    payload: ProductUpdate,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[Product, _write_admin],
) -> Product:
    fields = payload.model_dump(exclude_unset=True)
    return CatalogService(session).update_product(product_id, **fields)


@router.post(
    "/products/{product_id}/plans",
    status_code=status.HTTP_201_CREATED,
    response_model=PlanOut,
)
def create_plan(
    product_id: uuid.UUID,
    payload: PlanCreate,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[Plan, _write_admin],
) -> Plan:
    return CatalogService(session).create_plan(
        product_id,
        name=payload.name,
        description=payload.description,
        interval_unit=payload.interval_unit,
        interval_count=payload.interval_count,
        trial_days=payload.trial_days,
    )


@router.get("/products/{product_id}/plans", response_model=list[PlanOut])
def list_plans(
    product_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[Plan, _read_staff],
) -> list[Plan]:
    return CatalogService(session).list_plans(product_id)


@router.get("/plans/{plan_id}", response_model=PlanOut)
def get_plan(
    plan_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[Plan, _read_staff],
) -> Plan:
    return CatalogService(session).get_plan(plan_id)


@router.patch("/plans/{plan_id}", response_model=PlanOut)
def update_plan(
    plan_id: uuid.UUID,
    payload: PlanUpdate,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[Plan, _write_admin],
) -> Plan:
    fields = payload.model_dump(exclude_unset=True)
    return CatalogService(session).update_plan(plan_id, **fields)


@router.post(
    "/plans/{plan_id}/prices",
    status_code=status.HTTP_201_CREATED,
    response_model=PriceOut,
)
def create_price(
    plan_id: uuid.UUID,
    payload: PriceCreate,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[Price, _write_admin],
) -> Price:
    return CatalogService(session).create_price(
        plan_id, currency=payload.currency, unit_amount_minor=payload.unit_amount_minor
    )


@router.get("/plans/{plan_id}/prices", response_model=list[PriceOut])
def list_prices(
    plan_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[Price, _read_staff],
) -> list[Price]:
    return CatalogService(session).list_prices(plan_id)
