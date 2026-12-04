"""Database access for the product catalog."""

from __future__ import annotations

import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.catalog import Plan, PlanStatus, Price, Product, TaxRate, UsagePrice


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
        """Active plans with a live price in ``currency`` (customer-safe)."""
        rows = self._session.execute(
            select(Plan, Product, Price)
            .join(Product, Product.id == Plan.product_id)
            .join(Price, Price.plan_id == Plan.id)
            .where(
                Plan.status == PlanStatus.active,
                Product.is_archived.is_(False),
                Price.currency == currency,
                Price.is_archived.is_(False),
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
