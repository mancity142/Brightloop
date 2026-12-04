"""Catalog business logic: products, plans, prices, tax rates."""

from __future__ import annotations

import uuid

from app.core.clock import utcnow
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.core.money import is_valid_currency
from app.models.catalog import (
    IntervalUnit,
    Plan,
    PlanStatus,
    Price,
    Product,
    TaxRate,
    UsagePrice,
)
from app.repositories.catalog_repository import CatalogRepository
from app.schemas.catalog import AvailablePlanOut
from app.services.usage_service import normalize_metric_key


class CatalogService:
    def __init__(self, session) -> None:
        self._repo = CatalogRepository(session)

    def list_available_plans(self, *, currency: str) -> list[AvailablePlanOut]:
        """Plans a customer can switch to: active plans with a live price
        in ``currency``. Drafts, archived plans and archived prices never
        appear - customers see only what is purchasable."""
        code = currency.upper()
        if not is_valid_currency(code):
            raise ValidationError(
                "Unsupported currency.", details={"field": "currency"}
            )
        return [
            AvailablePlanOut(
                plan_id=plan.id,
                plan_name=plan.name,
                product_name=product.name,
                interval_unit=plan.interval_unit,
                interval_count=plan.interval_count,
                price_id=price.id,
                currency=price.currency,
                unit_amount_minor=price.unit_amount_minor,
            )
            for plan, product, price in self._repo.list_available_plans(code)
        ]

    # -- Products ---------------------------------------------------------

    def create_product(self, *, name: str, description: str | None) -> Product:
        return self._repo.create_product(name=name, description=description)

    def get_product(self, product_id: uuid.UUID) -> Product:
        product = self._repo.get_product(product_id)
        if product is None:
            raise NotFoundError("Product not found.")
        return product

    def list_products(self, *, limit: int, offset: int) -> list[Product]:
        return self._repo.list_products(limit=limit, offset=offset)

    def update_product(
        self,
        product_id: uuid.UUID,
        *,
        name: str | None = None,
        description: str | None = None,
        is_archived: bool | None = None,
    ) -> Product:
        product = self.get_product(product_id)
        if name is not None:
            product.name = name
        if is_archived is not None:
            product.is_archived = is_archived
        if description is not None:
            product.description = description or None
        return product

    # -- Plans ------------------------------------------------------------

    def create_plan(
        self,
        product_id: uuid.UUID,
        *,
        name: str,
        description: str | None,
        interval_unit: IntervalUnit,
        interval_count: int,
        trial_days: int,
    ) -> Plan:
        self.get_product(product_id)  # 404 when the product is missing
        return self._repo.create_plan(
            product_id=product_id,
            name=name,
            description=description,
            interval_unit=interval_unit,
            interval_count=interval_count,
            trial_days=trial_days,
        )

    def get_plan(self, plan_id: uuid.UUID) -> Plan:
        plan = self._repo.get_plan(plan_id)
        if plan is None:
            raise NotFoundError("Plan not found.")
        return plan

    def list_plans(self, product_id: uuid.UUID) -> list[Plan]:
        self.get_product(product_id)
        return self._repo.list_plans_for_product(product_id)

    def update_plan(
        self,
        plan_id: uuid.UUID,
        *,
        name: str | None = None,
        description: str | None = None,
        trial_days: int | None = None,
        status: PlanStatus | None = None,
    ) -> Plan:
        plan = self.get_plan(plan_id)
        if status is not None and status != plan.status:
            # Allowed transitions: draft -> active -> archived; archived final.
            allowed = {
                (PlanStatus.draft, PlanStatus.active),
                (PlanStatus.draft, PlanStatus.archived),
                (PlanStatus.active, PlanStatus.archived),
            }
            if (plan.status, status) not in allowed:
                raise ValidationError(
                    f"Cannot change plan status from {plan.status.value} to {status.value}.",
                    details={"field": "status"},
                )
            plan.status = status
        if name is not None:
            plan.name = name
        if trial_days is not None:
            plan.trial_days = trial_days
        if description is not None:
            plan.description = description or None
        return plan

    # -- Prices -----------------------------------------------------------

    def create_price(
        self, plan_id: uuid.UUID, *, currency: str, unit_amount_minor: int
    ) -> Price:
        plan = self.get_plan(plan_id)
        currency = currency.upper()
        if not is_valid_currency(currency):
            raise ValidationError(
                f"Unsupported currency {currency!r}.",
                details={"field": "currency"},
            )
        if plan.status == PlanStatus.archived:
            raise ValidationError(
                "Cannot add prices to an archived plan.",
                details={"field": "status"},
            )
        existing = self._repo.get_active_price(plan_id, currency)
        if existing is not None:
            raise ConflictError(
                f"An active {currency} price already exists for this plan. "
                "Archive it before adding a new one."
            )
        return self._repo.create_price(
            plan_id=plan_id, currency=currency, unit_amount_minor=unit_amount_minor
        )

    def list_prices(self, plan_id: uuid.UUID) -> list[Price]:
        self.get_plan(plan_id)
        return self._repo.list_prices_for_plan(plan_id)

    # -- Usage prices -----------------------------------------------------

    def create_usage_price(
        self,
        plan_id: uuid.UUID,
        *,
        currency: str,
        metric_key: str,
        unit_amount_minor: int,
        included_quantity: int = 0,
    ) -> UsagePrice:
        plan = self.get_plan(plan_id)
        code = currency.upper()
        if not is_valid_currency(code):
            raise ValidationError(
                f"Unsupported currency {code!r}.",
                details={"field": "currency"},
            )
        if plan.status == PlanStatus.archived:
            raise ValidationError(
                "Cannot add usage prices to an archived plan.",
                details={"field": "status"},
            )
        if unit_amount_minor <= 0:
            raise ValidationError(
                "The unit amount must be positive.",
                details={"field": "unit_amount_minor"},
            )
        if included_quantity < 0:
            raise ValidationError(
                "The included quantity cannot be negative.",
                details={"field": "included_quantity"},
            )
        key = normalize_metric_key(metric_key)
        existing = self._repo.get_active_usage_price(plan_id, code, key)
        if existing is not None:
            raise ConflictError(
                f"An active {code} usage price for {key} already exists on this "
                "plan. Archive it before adding a new one."
            )
        return self._repo.create_usage_price(
            plan_id=plan_id,
            currency=code,
            metric_key=key,
            unit_amount_minor=unit_amount_minor,
            included_quantity=included_quantity,
        )

    def list_usage_prices(self, plan_id: uuid.UUID) -> list[UsagePrice]:
        self.get_plan(plan_id)
        return self._repo.list_usage_prices_for_plan(plan_id)

    def archive_usage_price(self, usage_price_id: uuid.UUID) -> UsagePrice:
        usage_price = self._repo.get_usage_price(usage_price_id)
        if usage_price is None:
            raise NotFoundError("Usage price not found.")
        if usage_price.archived_at is not None:
            raise ConflictError("This usage price is already archived.")
        usage_price.archived_at = utcnow()
        return usage_price

    # -- Taxes ------------------------------------------------------------

    def create_tax(
        self,
        *,
        name: str,
        basis_points: int,
        jurisdiction: str | None,
        is_default: bool,
    ) -> TaxRate:
        tax = self._repo.create_tax(
            name=name, basis_points=basis_points, jurisdiction=jurisdiction,
            is_default=is_default,
        )
        if is_default:
            self._repo.clear_default_tax(exclude_id=tax.id)
        return tax

    def get_tax(self, tax_id: uuid.UUID) -> TaxRate:
        tax = self._repo.get_tax(tax_id)
        if tax is None:
            raise NotFoundError("Tax rate not found.")
        return tax

    def list_taxes(self) -> list[TaxRate]:
        return self._repo.list_taxes()

    def update_tax(
        self,
        tax_id: uuid.UUID,
        *,
        name: str | None = None,
        basis_points: int | None = None,
        jurisdiction: str | None = None,
        is_default: bool | None = None,
        is_active: bool | None = None,
    ) -> TaxRate:
        tax = self.get_tax(tax_id)
        if name is not None:
            tax.name = name
        if basis_points is not None:
            tax.basis_points = basis_points
        if jurisdiction is not None:
            tax.jurisdiction = jurisdiction or None
        if is_active is not None:
            if tax.is_default and not is_active:
                raise ValidationError(
                    "The default tax rate cannot be deactivated; set another default first.",
                    details={"field": "is_active"},
                )
            tax.is_active = is_active
        if is_default is True:
            tax.is_default = True
            self._repo.clear_default_tax(exclude_id=tax.id)
        elif is_default is False:
            tax.is_default = False
        return tax
