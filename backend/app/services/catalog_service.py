"""Catalog business logic: products, plans, prices, tax rates."""

from __future__ import annotations

import uuid
from datetime import datetime

from app.core.clock import utcnow
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.core.money import is_valid_currency
from app.models.catalog import (
    IntervalUnit,
    Plan,
    PlanStatus,
    Price,
    Product,
    ProductVariant,
    StockMovement,
    StockMovementReason,
    TaxRate,
    UsagePrice,
)
from app.repositories.catalog_repository import CatalogRepository
from app.schemas.catalog import AvailablePlanOut, VariantStockOut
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

    def create_product(
        self,
        *,
        name: str,
        description: str | None,
        cost_price_minor: int = 0,
    ) -> Product:
        if cost_price_minor < 0:
            raise ValidationError(
                "The cost price cannot be negative.",
                details={"field": "cost_price_minor"},
            )
        return self._repo.create_product(
            name=name,
            description=description,
            cost_price_minor=cost_price_minor,
        )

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
        cost_price_minor: int | None = None,
        is_archived: bool | None = None,
    ) -> Product:
        product = self.get_product(product_id)
        if name is not None:
            product.name = name
        if cost_price_minor is not None:
            if cost_price_minor < 0:
                raise ValidationError(
                    "The cost price cannot be negative.",
                    details={"field": "cost_price_minor"},
                )
            product.cost_price_minor = cost_price_minor
        if is_archived is not None:
            product.is_archived = is_archived
        if description is not None:
            product.description = description or None
        return product

    # -- Product variants -------------------------------------------------

    def create_variant(
        self,
        product_id: uuid.UUID,
        *,
        name: str,
        attribute_name: str | None,
        attribute_value: str | None,
        price_adjustment_minor: int,
        seats_per_unit: int = 1,
        track_inventory: bool = False,
        stock_on_hand: int = 0,
        is_active: bool,
        actor_id: uuid.UUID | None = None,
    ) -> ProductVariant:
        self.get_product(product_id)
        if self._repo.get_variant_by_name(product_id, name) is not None:
            raise ConflictError(
                f"A variant named {name!r} already exists on this product."
            )
        if seats_per_unit < 1:
            raise ValidationError(
                "A variant must consume at least one seat per unit.",
                details={"field": "seats_per_unit"},
            )
        if stock_on_hand < 0:
            raise ValidationError(
                "The initial stock cannot be negative.",
                details={"field": "stock_on_hand"},
            )
        if stock_on_hand > 0 and not track_inventory:
            raise ValidationError(
                "Enable inventory tracking to record an initial stock.",
                details={"field": "track_inventory"},
            )
        variant = self._repo.create_variant(
            product_id=product_id,
            name=name,
            attribute_name=attribute_name,
            attribute_value=attribute_value,
            price_adjustment_minor=price_adjustment_minor,
            seats_per_unit=seats_per_unit,
            track_inventory=track_inventory,
            stock_on_hand=stock_on_hand,
            is_active=is_active,
        )
        if track_inventory and stock_on_hand > 0:
            self._repo.create_stock_movement(
                variant_id=variant.id,
                delta=stock_on_hand,
                stock_after=stock_on_hand,
                reason=StockMovementReason.initial,
                note="Initial stock on variant creation.",
                created_by_id=actor_id,
            )
        return variant

    def get_variant(self, variant_id: uuid.UUID) -> ProductVariant:
        variant = self._repo.get_variant(variant_id)
        if variant is None:
            raise NotFoundError("Product variant not found.")
        return variant

    def list_variants(
        self, product_id: uuid.UUID, *, active_only: bool = False
    ) -> list[ProductVariant]:
        self.get_product(product_id)
        return self._repo.list_variants_for_product(
            product_id, active_only=active_only
        )

    def update_variant(
        self,
        variant_id: uuid.UUID,
        *,
        name: str | None = None,
        attribute_name: str | None = None,
        attribute_value: str | None = None,
        price_adjustment_minor: int | None = None,
        seats_per_unit: int | None = None,
        track_inventory: bool | None = None,
        is_active: bool | None = None,
    ) -> ProductVariant:
        variant = self.get_variant(variant_id)
        if name is not None and name != variant.name:
            if self._repo.get_variant_by_name(variant.product_id, name) is not None:
                raise ConflictError(
                    f"A variant named {name!r} already exists on this product."
                )
            variant.name = name
        if attribute_name is not None:
            variant.attribute_name = attribute_name or None
        if attribute_value is not None:
            variant.attribute_value = attribute_value or None
        if price_adjustment_minor is not None:
            variant.price_adjustment_minor = price_adjustment_minor
        if seats_per_unit is not None:
            if seats_per_unit < 1:
                raise ValidationError(
                    "A variant must consume at least one seat per unit.",
                    details={"field": "seats_per_unit"},
                )
            variant.seats_per_unit = seats_per_unit
        if track_inventory is not None and track_inventory != variant.track_inventory:
            if track_inventory:
                # Enabling tracking must not immediately oversell: live
                # subscriptions already hold seats and are not re-priced.
                reserved = self._repo.reserved_seats(variant.id)
                if reserved > variant.stock_on_hand:
                    raise ConflictError(
                        "Stock on hand is below the seats already reserved by "
                        "live subscriptions; restock before enabling tracking.",
                        details={
                            "variant_id": str(variant.id),
                            "reserved_seats": reserved,
                            "stock_on_hand": variant.stock_on_hand,
                        },
                    )
            variant.track_inventory = track_inventory
        if is_active is not None:
            variant.is_active = is_active
        return variant

    def resolve_variant(
        self,
        *,
        product_id: uuid.UUID,
        variant_id: uuid.UUID | None,
        for_update: bool = False,
    ) -> ProductVariant | None:
        """Validate that ``variant_id`` is an active variant of ``product_id``.

        ``for_update`` takes the row lock used when a variant's seats are
        about to be reserved, so availability is computed under the same lock
        that serialises concurrent subscriptions.
        """
        if variant_id is None:
            return None
        variant = (
            self._repo.get_variant_for_update(variant_id)
            if for_update
            else self._repo.get_variant(variant_id)
        )
        if variant is None or variant.product_id != product_id:
            raise ValidationError(
                "This variant does not belong to the selected product.",
                details={"field": "variant_id"},
            )
        if not variant.is_active:
            raise ValidationError(
                "This product variant is no longer available.",
                details={"field": "variant_id"},
            )
        return variant

    # -- Variant inventory / seats ---------------------------------------

    def get_variant_stock(self, variant_id: uuid.UUID) -> VariantStockOut:
        variant = self.get_variant(variant_id)
        reserved = self._repo.reserved_seats(variant_id)
        available = (
            variant.stock_on_hand - reserved if variant.track_inventory else 0
        )
        return VariantStockOut(
            variant_id=variant.id,
            track_inventory=variant.track_inventory,
            seats_per_unit=variant.seats_per_unit,
            stock_on_hand=variant.stock_on_hand,
            reserved_seats=reserved,
            available_seats=available,
        )

    def assert_seat_capacity(
        self,
        variant: ProductVariant,
        *,
        seats: int,
        exclude_subscription_id: uuid.UUID | None = None,
    ) -> None:
        """Reject a reservation that stock cannot cover (tracked variants)."""
        if not variant.track_inventory:
            return
        reserved = self._repo.reserved_seats(
            variant.id, exclude_subscription_id=exclude_subscription_id
        )
        available = variant.stock_on_hand - reserved
        if seats > available:
            raise ConflictError(
                "Not enough stock for the requested variant quantity.",
                details={
                    "variant_id": str(variant.id),
                    "requested_seats": seats,
                    "reserved_seats": reserved,
                    "stock_on_hand": variant.stock_on_hand,
                    "available_seats": max(0, available),
                },
            )

    def adjust_stock(
        self,
        variant_id: uuid.UUID,
        *,
        delta: int,
        reason: StockMovementReason,
        note: str | None,
        actor_id: uuid.UUID | None,
    ) -> StockMovement:
        """Append one movement; the ledger and balance change together."""
        variant = self._repo.get_variant_for_update(variant_id)
        if variant is None:
            raise NotFoundError("Product variant not found.")
        if not variant.track_inventory:
            raise ValidationError(
                "Enable inventory tracking before adjusting stock.",
                details={"field": "track_inventory"},
            )
        if delta == 0:
            raise ValidationError(
                "A stock movement must change the balance.",
                details={"field": "delta"},
            )
        new_stock = variant.stock_on_hand + delta
        if new_stock < 0:
            raise ValidationError(
                "Stock on hand cannot become negative.",
                details={"field": "delta", "stock_on_hand": variant.stock_on_hand},
            )
        reserved = self._repo.reserved_seats(variant_id)
        if new_stock < reserved:
            raise ConflictError(
                "Stock cannot drop below the seats reserved by live subscriptions.",
                details={
                    "variant_id": str(variant.id),
                    "reserved_seats": reserved,
                    "stock_on_hand": variant.stock_on_hand,
                    "requested_stock": new_stock,
                },
            )
        movement = self._repo.create_stock_movement(
            variant_id=variant.id,
            delta=delta,
            stock_after=new_stock,
            reason=reason,
            note=note,
            created_by_id=actor_id,
        )
        variant.stock_on_hand = new_stock
        return movement

    def list_stock_movements(
        self, variant_id: uuid.UUID, *, limit: int = 50
    ) -> list[StockMovement]:
        self.get_variant(variant_id)
        return self._repo.list_stock_movements(variant_id, limit=limit)

    # -- Sell rules -------------------------------------------------------

    @staticmethod
    def ensure_available(plan: Plan, *, at: datetime | None = None) -> None:
        """Reject plans outside their availability window (Sprint 2)."""
        when = at or utcnow()
        if plan.valid_from is not None and when < plan.valid_from:
            raise ValidationError(
                "This plan is not available yet.",
                details={"field": "plan_id"},
            )
        if plan.valid_to is not None and when >= plan.valid_to:
            raise ValidationError(
                "This plan is no longer available.",
                details={"field": "plan_id"},
            )

    @staticmethod
    def ensure_minimum_quantity(plan: Plan, quantity: int) -> None:
        minimum = plan.minimum_quantity or 1
        if quantity < minimum:
            raise ValidationError(
                f"This plan requires a minimum quantity of {minimum}.",
                details={"field": "quantity", "minimum_quantity": minimum},
            )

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
        minimum_quantity: int = 1,
        valid_from: datetime | None = None,
        valid_to: datetime | None = None,
        auto_close_on_end: bool = False,
    ) -> Plan:
        self.get_product(product_id)  # 404 when the product is missing
        self._ensure_window(valid_from, valid_to)
        return self._repo.create_plan(
            product_id=product_id,
            name=name,
            description=description,
            interval_unit=interval_unit,
            interval_count=interval_count,
            trial_days=trial_days,
            minimum_quantity=minimum_quantity,
            valid_from=valid_from,
            valid_to=valid_to,
            auto_close_on_end=auto_close_on_end,
        )

    @staticmethod
    def _ensure_window(
        valid_from: datetime | None, valid_to: datetime | None
    ) -> None:
        if valid_from is not None and valid_to is not None and valid_to <= valid_from:
            raise ValidationError(
                "The availability window must end after it starts.",
                details={"field": "valid_to"},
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
        minimum_quantity: int | None = None,
        valid_from: datetime | None = None,
        valid_to: datetime | None = None,
        clear_valid_from: bool = False,
        clear_valid_to: bool = False,
        auto_close_on_end: bool | None = None,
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
        if minimum_quantity is not None:
            if minimum_quantity < 1:
                raise ValidationError(
                    "The minimum quantity must be at least 1.",
                    details={"field": "minimum_quantity"},
                )
            plan.minimum_quantity = minimum_quantity
        # ``valid_from``/``valid_to`` are only assigned when provided; an
        # explicit ``clear_*`` flag removes an existing boundary so the UI can
        # reopen an availability window (Sprint 2 re-audit).
        if clear_valid_from:
            plan.valid_from = None
        elif valid_from is not None:
            plan.valid_from = valid_from
        if clear_valid_to:
            plan.valid_to = None
        elif valid_to is not None:
            plan.valid_to = valid_to
        self._ensure_window(plan.valid_from, plan.valid_to)
        if auto_close_on_end is not None:
            plan.auto_close_on_end = auto_close_on_end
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
