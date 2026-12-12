"""Database access for the product catalog."""

from __future__ import annotations

import uuid

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models.catalog import (
    Plan,
    PlanStatus,
    Price,
    Product,
    ProductVariant,
    StockMovement,
    TaxRate,
    UsagePrice,
)
from app.models.subscriptions import LIVE_STATUSES, Subscription


class CatalogRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    # -- Products ---------------------------------------------------------

    def create_product(self, **fields: object) -> Product:
        product = Product(**fields)
        self._session.add(product)
        self._session.flush()
        return product

    def get_product(self, product_id: uuid.UUID) -> Product | None:
        return self._session.get(Product, product_id)

    def list_products(self, *, limit: int, offset: int) -> list[Product]:
        return list(
            self._session.scalars(
                select(Product).order_by(Product.created_at.desc()).limit(limit).offset(offset)
            )
        )

    # -- Product variants -------------------------------------------------

    def create_variant(self, **fields: object) -> ProductVariant:
        variant = ProductVariant(**fields)
        self._session.add(variant)
        self._session.flush()
        return variant

    def get_variant(self, variant_id: uuid.UUID) -> ProductVariant | None:
        return self._session.get(ProductVariant, variant_id)

    def get_variant_for_update(
        self, variant_id: uuid.UUID
    ) -> ProductVariant | None:
        """Row-locked read: serialises seat reservations for one variant."""
        return self._session.scalar(
            select(ProductVariant)
            .where(ProductVariant.id == variant_id)
            .with_for_update()
        )

    def get_variant_by_name(
        self, product_id: uuid.UUID, name: str
    ) -> ProductVariant | None:
        return self._session.scalar(
            select(ProductVariant).where(
                ProductVariant.product_id == product_id,
                ProductVariant.name == name,
            )
        )

    def list_variants_for_product(
        self, product_id: uuid.UUID, *, active_only: bool = False
    ) -> list[ProductVariant]:
        stmt = select(ProductVariant).where(
            ProductVariant.product_id == product_id
        )
        if active_only:
            stmt = stmt.where(ProductVariant.is_active.is_(True))
        return list(
            self._session.scalars(stmt.order_by(ProductVariant.created_at))
        )

    # -- Variant inventory -------------------------------------------------

    def reserved_seats(
        self,
        variant_id: uuid.UUID,
        *,
        exclude_subscription_id: uuid.UUID | None = None,
    ) -> int:
        """Seats held by live subscriptions (trialing/active/past_due/paused).

        Reservations are derived, never stored as stock movements: cancelling
        or expiring a subscription releases its seats immediately because it
        leaves ``LIVE_STATUSES``.
        """
        stmt = select(
            func.coalesce(func.sum(Subscription.seats_total), 0)
        ).where(
            Subscription.variant_id == variant_id,
            Subscription.status.in_(LIVE_STATUSES),
        )
        if exclude_subscription_id is not None:
            stmt = stmt.where(Subscription.id != exclude_subscription_id)
        return int(self._session.scalar(stmt) or 0)

    def create_stock_movement(self, **fields: object) -> StockMovement:
        movement = StockMovement(**fields)
        self._session.add(movement)
        self._session.flush()
        return movement

    def list_stock_movements(
        self, variant_id: uuid.UUID, *, limit: int
    ) -> list[StockMovement]:
        return list(
            self._session.scalars(
                select(StockMovement)
                .where(StockMovement.variant_id == variant_id)
                .order_by(StockMovement.created_at.desc(), StockMovement.id.desc())
                .limit(limit)
            )
        )

    # -- Plans ------------------------------------------------------------

    def create_plan(self, **fields: object) -> Plan:
        plan = Plan(**fields)
        self._session.add(plan)
        self._session.flush()
        return plan

    def get_plan(self, plan_id: uuid.UUID) -> Plan | None:
        return self._session.get(Plan, plan_id)

    def list_plans_for_product(self, product_id: uuid.UUID) -> list[Plan]:
        return list(
            self._session.scalars(
                select(Plan)
                .where(Plan.product_id == product_id)
                .order_by(Plan.created_at)
            )
        )

    # -- Prices -----------------------------------------------------------

    def get_price(self, price_id: uuid.UUID) -> Price | None:
        return self._session.get(Price, price_id)

    def get_active_price(self, plan_id: uuid.UUID, currency: str) -> Price | None:
        return self._session.scalar(
            select(Price).where(
                Price.plan_id == plan_id,
                Price.currency == currency,
                Price.is_archived.is_(False),
            )
        )

    def create_price(self, **fields: object) -> Price:
        price = Price(**fields)
        self._session.add(price)
        self._session.flush()
        return price

    def list_prices_for_plan(self, plan_id: uuid.UUID) -> list[Price]:
        return list(
            self._session.scalars(
                select(Price).where(Price.plan_id == plan_id).order_by(Price.created_at)
            )
        )

    # -- Usage prices -----------------------------------------------------

    def get_usage_price(self, usage_price_id: uuid.UUID) -> UsagePrice | None:
        return self._session.get(UsagePrice, usage_price_id)

    def get_active_usage_price(
        self, plan_id: uuid.UUID, currency: str, metric_key: str
    ) -> UsagePrice | None:
        return self._session.scalar(
            select(UsagePrice).where(
                UsagePrice.plan_id == plan_id,
                UsagePrice.currency == currency,
                UsagePrice.metric_key == metric_key,
                UsagePrice.archived_at.is_(None),
            )
        )

    def create_usage_price(self, **fields: object) -> UsagePrice:
        usage_price = UsagePrice(**fields)
        self._session.add(usage_price)
        self._session.flush()
        return usage_price

    def list_usage_prices_for_plan(self, plan_id: uuid.UUID) -> list[UsagePrice]:
        return list(
            self._session.scalars(
                select(UsagePrice)
                .where(UsagePrice.plan_id == plan_id)
                .order_by(UsagePrice.created_at, UsagePrice.metric_key)
            )
        )

    def list_available_plans(
        self, currency: str
    ) -> list[tuple[Plan, Product, Price]]:
        """Active plans with a live price in ``currency`` (customer-safe).

        Plans outside their availability window are hidden too: an expired or
        not-yet-started plan is not something a customer can switch to, even if
        its status is still ``active`` (Sprint 2 re-audit).
        """
        now = utcnow()
        rows = self._session.execute(
            select(Plan, Product, Price)
            .join(Product, Product.id == Plan.product_id)
            .join(Price, Price.plan_id == Plan.id)
            .where(
                Plan.status == PlanStatus.active,
                Product.is_archived.is_(False),
                Price.currency == currency,
                Price.is_archived.is_(False),
                or_(Plan.valid_from.is_(None), Plan.valid_from <= now),
                or_(Plan.valid_to.is_(None), Plan.valid_to > now),
            )
            .order_by(Product.name, Plan.name)
        ).all()
        return [(row[0], row[1], row[2]) for row in rows]

    # -- Taxes ------------------------------------------------------------

    def create_tax(self, **fields: object) -> TaxRate:
        tax = TaxRate(**fields)
        self._session.add(tax)
        self._session.flush()
        return tax

    def get_tax(self, tax_id: uuid.UUID) -> TaxRate | None:
        return self._session.get(TaxRate, tax_id)

    def list_taxes(self) -> list[TaxRate]:
        return list(self._session.scalars(select(TaxRate).order_by(TaxRate.created_at)))

    def clear_default_tax(self, exclude_id: uuid.UUID) -> None:
        self._session.execute(
            update(TaxRate)
            .where(TaxRate.is_default.is_(True), TaxRate.id != exclude_id)
            .values(is_default=False)
        )
