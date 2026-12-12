"""Product and plan catalog routes (admin writes, staff+admin reads)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.db import get_db
from app.models.catalog import (
    Plan,
    Price,
    Product,
    ProductVariant,
    StockMovement,
    StockMovementReason,
    UsagePrice,
)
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
    ProductVariantCreate,
    ProductVariantOut,
    ProductVariantUpdate,
    StockAdjustmentCreate,
    StockMovementOut,
    UsagePriceCreate,
    UsagePriceOut,
    VariantStockOut,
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
        name=payload.name,
        description=payload.description,
        cost_price_minor=payload.cost_price_minor,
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
    "/products/{product_id}/variants",
    status_code=status.HTTP_201_CREATED,
    response_model=ProductVariantOut,
)
def create_variant(
    product_id: uuid.UUID,
    payload: ProductVariantCreate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_admin],
) -> ProductVariant:
    return CatalogService(session).create_variant(
        product_id,
        name=payload.name,
        attribute_name=payload.attribute_name,
        attribute_value=payload.attribute_value,
        price_adjustment_minor=payload.price_adjustment_minor,
        seats_per_unit=payload.seats_per_unit,
        track_inventory=payload.track_inventory,
        stock_on_hand=payload.stock_on_hand,
        is_active=payload.is_active,
        actor_id=actor.id,
    )


@router.get(
    "/products/{product_id}/variants", response_model=list[ProductVariantOut]
)
def list_variants(
    product_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[ProductVariant, _read_staff],
    active_only: bool = False,
) -> list[ProductVariant]:
    return CatalogService(session).list_variants(
        product_id, active_only=active_only
    )


@router.get("/variants/{variant_id}", response_model=ProductVariantOut)
def get_variant(
    variant_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[ProductVariant, _read_staff],
) -> ProductVariant:
    return CatalogService(session).get_variant(variant_id)


@router.patch("/variants/{variant_id}", response_model=ProductVariantOut)
def update_variant(
    variant_id: uuid.UUID,
    payload: ProductVariantUpdate,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, _write_admin],
) -> ProductVariant:
    fields = payload.model_dump(exclude_unset=True)
    return CatalogService(session).update_variant(variant_id, **fields)


@router.get("/variants/{variant_id}/stock", response_model=VariantStockOut)
def get_variant_stock(
    variant_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, _read_staff],
) -> VariantStockOut:
    """Stock on hand, live seats reserved by subscriptions, and availability."""
    return CatalogService(session).get_variant_stock(variant_id)


@router.get(
    "/variants/{variant_id}/stock-movements",
    response_model=list[StockMovementOut],
)
def list_variant_stock_movements(
    variant_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, _read_staff],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[StockMovement]:
    """The append-only ledger behind the variant's current stock balance."""
    return CatalogService(session).list_stock_movements(
        variant_id, limit=limit
    )


@router.post(
    "/variants/{variant_id}/stock-adjustments",
    response_model=VariantStockOut,
)
def adjust_variant_stock(
    variant_id: uuid.UUID,
    payload: StockAdjustmentCreate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_admin],
) -> VariantStockOut:
    """Append a stock movement; direct balance edits are not supported."""
    service = CatalogService(session)
    service.adjust_stock(
        variant_id,
        delta=payload.delta,
        reason=StockMovementReason(payload.reason),
        note=payload.note,
        actor_id=actor.id,
    )
    return service.get_variant_stock(variant_id)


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
        minimum_quantity=payload.minimum_quantity,
        valid_from=payload.valid_from,
        valid_to=payload.valid_to,
        auto_close_on_end=payload.auto_close_on_end,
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


@router.post(
    "/plans/{plan_id}/usage-prices",
    status_code=status.HTTP_201_CREATED,
    response_model=UsagePriceOut,
)
def create_usage_price(
    plan_id: uuid.UUID,
    payload: UsagePriceCreate,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[UsagePrice, _write_admin],
) -> UsagePrice:
    """Add a metered price for one metric (Phase 68)."""
    return CatalogService(session).create_usage_price(
        plan_id,
        currency=payload.currency,
        metric_key=payload.metric_key,
        unit_amount_minor=payload.unit_amount_minor,
        included_quantity=payload.included_quantity,
    )


@router.get(
    "/plans/{plan_id}/usage-prices", response_model=list[UsagePriceOut]
)
def list_usage_prices(
    plan_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[UsagePrice, _read_staff],
) -> list[UsagePrice]:
    return CatalogService(session).list_usage_prices(plan_id)


@router.post(
    "/usage-prices/{usage_price_id}/archive", response_model=UsagePriceOut
)
def archive_usage_price(
    usage_price_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[UsagePrice, _write_admin],
) -> UsagePrice:
    """Archive a metered price; it still governs periods that already started."""
    return CatalogService(session).archive_usage_price(usage_price_id)
