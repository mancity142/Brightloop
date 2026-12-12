"""Quote business logic: build priced offers, send/accept/decline.

Totals are always computed server-side from the referenced price row; client
input can never inject amounts (no floats for money - DECISIONS-003).

Sprint 2 adds reusable ``QuoteTemplate`` defaults, multi-line quotes
(``QuoteLineItem``), product variants (snapshot on every line), payment terms,
human-readable ``QT-000001`` numbers and durable expiry. Accepting an expired
quote must persist the ``expired`` status even though the API layer rolls back
error responses, so expiry is committed through a separate session.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import structlog

from app.core.clock import utcnow
from app.core.db import get_session_factory
from app.core.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.money import round_half_up
from app.core.state_machine import assert_quote_transition
from app.models.catalog import PlanStatus
from app.models.quotes import Quote, QuoteLineItem, QuoteStatus, QuoteTemplate
from app.models.user import User, UserRole
from app.repositories.billing_repository import QuoteRepository, SubscriptionRepository
from app.repositories.catalog_repository import CatalogRepository
from app.repositories.user_repository import UserRepository
from app.services.catalog_service import CatalogService
from app.services.discount_service import DiscountService, compute_discount_minor
from app.services.document_numbers import next_document_number

logger = structlog.get_logger(__name__)

QUOTE_PREFIX = "QT"


def _allocate(total: int, weights: list[int]) -> list[int]:
    """Split ``total`` across ``weights`` with integer largest-remainder.

    The shares always sum exactly to ``total`` (never round-the-sum drift).
    """
    weight_sum = sum(weights)
    if total <= 0 or weight_sum <= 0:
        return [0 for _ in weights]
    raw = [(total * weight) // weight_sum for weight in weights]
    remainder = total - sum(raw)
    if remainder:
        # Hand out the leftover units to the largest fractional parts.
        fractions = sorted(
            range(len(weights)),
            key=lambda i: (total * weights[i]) % weight_sum,
            reverse=True,
        )
        for i in fractions[:remainder]:
            raw[i] += 1
    return raw


class QuoteService:
    def __init__(self, session) -> None:
        self._session = session
        self.quotes = QuoteRepository(session)
        self.subscriptions = SubscriptionRepository(session)
        self.catalog = CatalogRepository(session)
        self.users = UserRepository(session)
        self._discount_service = DiscountService(session)

    # -- Templates --------------------------------------------------------

    def create_template(
        self,
        *,
        name: str,
        description: str | None,
        default_plan_id: uuid.UUID | None,
        default_validity_days: int,
        default_payment_terms_days: int | None,
        is_active: bool,
        line_items: list[dict],
    ) -> QuoteTemplate:
        if self.quotes.get_template_by_name(name) is not None:
            raise ConflictError(f"A quote template named {name!r} already exists.")
        if default_plan_id is not None and self.catalog.get_plan(default_plan_id) is None:
            raise NotFoundError("Plan not found.")
        for item in line_items:
            if self.catalog.get_product(item["product_id"]) is None:
                raise NotFoundError("Product not found.")
            if item.get("variant_id") is not None:
                CatalogService(self._session).resolve_variant(
                    product_id=item["product_id"], variant_id=item["variant_id"]
                )
        template = self.quotes.create_template(
            name=name,
            description=description,
            default_plan_id=default_plan_id,
            default_validity_days=default_validity_days,
            default_payment_terms_days=default_payment_terms_days,
            is_active=is_active,
        )
        for item in line_items:
            template.line_items.append(
                _template_line_from(item)
            )
        self._session.flush()
        return template

    def get_template(self, template_id: uuid.UUID) -> QuoteTemplate:
        template = self.quotes.get_template(template_id)
        if template is None:
            raise NotFoundError("Quote template not found.")
        return template

    def list_templates(self) -> list[QuoteTemplate]:
        return self.quotes.list_templates()

    # -- Creation ---------------------------------------------------------

    def create_quote(
        self,
        *,
        actor: User,
        customer_id: uuid.UUID,
        plan_id: uuid.UUID,
        price_id: uuid.UUID,
        discount_id: uuid.UUID | None,
        tax_rate_id: uuid.UUID | None,
        quantity: int,
        expires_in_days: int | None,
        notes: str | None,
        variant_id: uuid.UUID | None = None,
        template_id: uuid.UUID | None = None,
        payment_terms_days: int | None = None,
        line_items: list | None = None,
    ) -> Quote:
        customer = self.users.get_by_id(customer_id)
        if customer is None or not customer.is_active:
            raise NotFoundError("Customer not found.")
        if customer.role != UserRole.customer:
            raise ValidationError(
                "Quotes can only be issued to customer accounts.",
                details={"field": "customer_id"},
            )

        plan = self.catalog.get_plan(plan_id)
        if plan is None:
            raise NotFoundError("Plan not found.")
        price = self.catalog.get_price(price_id)
        if price is None or price.plan_id != plan_id:
            raise NotFoundError("Price not found for this plan.")
        if price.is_archived:
            raise ValidationError(
                "This price is archived; quote an active price instead.",
                details={"field": "price_id"},
            )
        if plan.status != PlanStatus.active:
            raise ValidationError(
                f"Plans in status {plan.status.value!r} cannot be quoted.",
                details={"field": "plan_id"},
            )
        CatalogService.ensure_available(plan)
        CatalogService.ensure_minimum_quantity(plan, quantity)

        template = None
        if template_id is not None:
            template = self.get_template(template_id)
            if not template.is_active:
                raise ValidationError(
                    "This quote template is inactive.",
                    details={"field": "template_id"},
                )
            if payment_terms_days is None:
                payment_terms_days = template.default_payment_terms_days
            if not line_items:
                line_items = [
                    {
                        "product_id": item.product_id,
                        "variant_id": item.variant_id,
                        "description": item.description,
                        "quantity": item.quantity,
                        "unit_amount_minor": item.unit_amount_minor,
                        "tax_rate_id": item.tax_rate_id,
                    }
                    for item in template.line_items
                ]

        # Template supplies the validity window when the request omits one
        # (Sprint 2 re-audit: the stored default was never applied).
        if expires_in_days is None:
            expires_in_days = (
                template.default_validity_days if template is not None else 30
            )

        tax_rate = None
        if tax_rate_id is not None:
            tax_rate = self.catalog.get_tax(tax_rate_id)
            if tax_rate is None or not tax_rate.is_active:
                raise NotFoundError("Tax rate not found.")

        discount = None
        if discount_id is not None:
            from app.repositories.discount_repository import DiscountRepository

            discount = DiscountRepository(self._session).get(discount_id)
            if discount is None:
                raise NotFoundError("Discount not found.")
            self._discount_service.redeemable(discount, currency=price.currency)

        variant = CatalogService(self._session).resolve_variant(
            product_id=plan.product_id, variant_id=variant_id
        )
        quote_seats_per_unit = (
            variant.seats_per_unit if variant is not None else 1
        )
        quote_seats_total = quantity * quote_seats_per_unit
        unit_amount_minor = price.unit_amount_minor + (
            variant.price_adjustment_minor if variant is not None else 0
        )
        if unit_amount_minor <= 0:
            raise ValidationError(
                "The variant adjustment makes the unit price non-positive.",
                details={"field": "variant_id"},
            )

        if line_items:
            computed = self._compute_lines(
                plan=plan,
                price=price,
                plan_variant=variant,
                lines=line_items,
                quote_tax_rate_id=tax_rate_id,
                discount=discount,
            )
        else:
            computed = self._compute_single_line(
                plan=plan,
                quantity=quantity,
                unit_amount_minor=unit_amount_minor,
                tax_rate=tax_rate,
                discount=discount,
                variant=variant,
            )

        number = next_document_number(
            self._session, name="quote", prefix=QUOTE_PREFIX
        )
        quote = self.quotes.create(
            number=number,
            customer_id=customer_id,
            created_by_id=actor.id,
            template_id=template_id,
            plan_id=plan_id,
            price_id=price_id,
            discount_id=discount_id,
            tax_rate_id=tax_rate_id,
            quantity=quantity,
            variant_id=variant_id,
            variant_label=variant.name if variant is not None else None,
            variant_price_adjustment_minor=(
                variant.price_adjustment_minor if variant is not None else 0
            ),
            seats_per_unit=quote_seats_per_unit,
            seats_total=quote_seats_total,
            payment_terms_days=payment_terms_days,
            status=QuoteStatus.draft,
            currency=price.currency,
            unit_amount_minor=unit_amount_minor,
            subtotal_minor=computed["subtotal_minor"],
            discount_minor=computed["discount_minor"],
            tax_minor=computed["tax_minor"],
            total_minor=computed["total_minor"],
            notes=notes,
            expires_at=utcnow() + timedelta(days=expires_in_days),
        )
        for position, line in enumerate(computed["lines"]):
            quote.line_items.append(_quote_line_from(line, position))
        self._session.flush()
        return quote

    def _compute_single_line(
        self,
        *,
        plan,
        quantity: int,
        unit_amount_minor: int,
        tax_rate,
        discount,
        variant,
    ) -> dict:
        subtotal_minor = unit_amount_minor * quantity
        discount_minor = (
            compute_discount_minor(
                discount, subtotal_minor=subtotal_minor, has_prior_invoice=False
            )
            if discount
            else 0
        )
        net_minor = subtotal_minor - discount_minor
        tax_minor = round_half_up(net_minor, tax_rate.basis_points) if tax_rate else 0
        label = plan.name + (f" [{variant.name}]" if variant is not None else "")
        line = {
            "product_id": plan.product_id,
            "variant_id": variant.id if variant is not None else None,
            "description": label,
            "quantity": quantity,
            "unit_amount_minor": unit_amount_minor,
            "tax_rate_id": tax_rate.id if tax_rate else None,
            "tax_basis_points": tax_rate.basis_points if tax_rate else 0,
            "line_subtotal_minor": subtotal_minor,
            "discount_minor": discount_minor,
            "tax_minor": tax_minor,
            "line_total_minor": net_minor + tax_minor,
            "variant_label": variant.name if variant is not None else None,
            "variant_price_adjustment_minor": (
                variant.price_adjustment_minor if variant is not None else 0
            ),
            "seats_per_unit": (
                variant.seats_per_unit if variant is not None else 1
            ),
            "seats_total": quantity
            * (variant.seats_per_unit if variant is not None else 1),
        }
        return {
            "subtotal_minor": subtotal_minor,
            "discount_minor": discount_minor,
            "tax_minor": tax_minor,
            "total_minor": net_minor + tax_minor,
            "lines": [line],
        }

    def _compute_lines(
        self,
        *,
        plan,
        price,
        plan_variant,
        lines: list,
        quote_tax_rate_id: uuid.UUID | None,
        discount,
    ) -> dict:
        prepared: list[dict] = []
        for raw in lines:
            item = raw if isinstance(raw, dict) else raw.model_dump()
            product_id = item["product_id"]
            product = self.catalog.get_product(product_id)
            if product is None:
                raise NotFoundError("Product not found.")
            if product.is_archived:
                raise ValidationError(
                    "This product is archived and cannot be quoted.",
                    details={"field": "product_id"},
                )
            variant = CatalogService(self._session).resolve_variant(
                product_id=product_id, variant_id=item.get("variant_id")
            )
            # A line for the quoted plan inherits the header variant when it
            # omits one: the unit price already applies that adjustment, so
            # the label, variant id and seat snapshot must match it.
            line_variant = variant
            if (
                line_variant is None
                and plan_variant is not None
                and product_id == plan.product_id
            ):
                line_variant = plan_variant
            unit = item.get("unit_amount_minor")
            if unit is None:
                if product_id != plan.product_id:
                    raise ValidationError(
                        "A unit amount is required for products outside the "
                        "quote's plan.",
                        details={"field": "unit_amount_minor"},
                    )
                unit = price.unit_amount_minor + (
                    line_variant.price_adjustment_minor
                    if line_variant is not None
                    else 0
                )
            unit = int(unit)
            if unit <= 0:
                raise ValidationError(
                    "The line unit amount must be positive.",
                    details={"field": "unit_amount_minor"},
                )
            tax_id = item.get("tax_rate_id") or quote_tax_rate_id
            tax_bp = 0
            if tax_id is not None:
                tax = self.catalog.get_tax(tax_id)
                if tax is None or not tax.is_active:
                    raise NotFoundError("Tax rate not found.")
                tax_bp = tax.basis_points
            quantity = int(item.get("quantity") or 1)
            prepared.append(
                {
                    "product_id": product_id,
                    "variant_id": line_variant.id if line_variant is not None else None,
                    "description": item.get("description")
                    or product.name
                    + (
                        f" [{line_variant.name}]"
                        if line_variant is not None
                        else ""
                    ),
                    "quantity": quantity,
                    "unit_amount_minor": unit,
                    "tax_rate_id": tax_id,
                    "tax_basis_points": tax_bp,
                    "line_subtotal_minor": unit * quantity,
                    "variant_label": (
                        line_variant.name if line_variant is not None else None
                    ),
                    "variant_price_adjustment_minor": (
                        line_variant.price_adjustment_minor
                        if line_variant is not None
                        else 0
                    ),
                    "seats_per_unit": (
                        line_variant.seats_per_unit
                        if line_variant is not None
                        else 1
                    ),
                    "seats_total": quantity
                    * (
                        line_variant.seats_per_unit
                        if line_variant is not None
                        else 1
                    ),
                }
            )

        subtotal_minor = sum(line["line_subtotal_minor"] for line in prepared)
        discount_minor = (
            compute_discount_minor(
                discount, subtotal_minor=subtotal_minor, has_prior_invoice=False
            )
            if discount
            else 0
        )
        shares = _allocate(
            discount_minor, [line["line_subtotal_minor"] for line in prepared]
        )
        tax_total = 0
        for line, share in zip(prepared, shares, strict=True):
            net = line["line_subtotal_minor"] - share
            line_tax = round_half_up(net, line["tax_basis_points"])
            line["discount_minor"] = share
            line["tax_minor"] = line_tax
            line["line_total_minor"] = net + line_tax
            tax_total += line_tax

        return {
            "subtotal_minor": subtotal_minor,
            "discount_minor": discount_minor,
            "tax_minor": tax_total,
            "total_minor": subtotal_minor - discount_minor + tax_total,
            "lines": prepared,
        }

    # -- Lookup -----------------------------------------------------------

    def get_quote(self, quote_id: uuid.UUID, *, actor: User) -> Quote:
        quote = self.quotes.get(quote_id)
        if quote is None:
            raise NotFoundError("Quote not found.")
        if actor.role == UserRole.customer and quote.customer_id != actor.id:
            raise PermissionDeniedError("This quote belongs to another customer.")
        return quote

    def list_quotes(self, *, actor: User, customer_id: uuid.UUID | None,
                    status: QuoteStatus | None, limit: int, offset: int
                    ) -> list[Quote]:
        if actor.role == UserRole.customer:
            # Customers only ever see their own quotes.
            customer_id = actor.id
        return self.quotes.list_for(
            customer_id=customer_id, status=status, limit=limit, offset=offset
        )

    # -- Lifecycle --------------------------------------------------------

    def send_quote(self, quote_id: uuid.UUID, *, actor: User) -> Quote:
        if actor.role == UserRole.customer:
            raise PermissionDeniedError("Only staff can send quotes.")
        quote = self.get_quote(quote_id, actor=actor)
        assert_quote_transition(quote.status, QuoteStatus.sent)
        quote.status = QuoteStatus.sent
        if quote.expires_at is None:
            quote.expires_at = utcnow() + timedelta(days=30)
        return quote

    def decline_quote(self, quote_id: uuid.UUID, *, actor: User) -> Quote:
        quote = self.get_quote(quote_id, actor=actor)
        assert_quote_transition(quote.status, QuoteStatus.declined)
        quote.status = QuoteStatus.declined
        return quote

    def accept_quote(self, quote_id: uuid.UUID, *, actor: User) -> Quote:
        """Mark a sent, unexpired quote accepted (subscription creation is
        handled by :class:`SubscriptionService.create_from_quote`)."""
        quote = self.get_quote(quote_id, actor=actor)
        if quote.status == QuoteStatus.accepted:
            raise ConflictError("This quote has already been accepted.")
        assert_quote_transition(quote.status, QuoteStatus.accepted)
        now = utcnow()
        if quote.expires_at is not None and quote.expires_at <= now:
            self._persist_expired(quote.id)
            raise ValidationError("This quote has expired.")
        quote.status = QuoteStatus.accepted
        quote.accepted_at = now
        return quote

    @staticmethod
    def _persist_expired(quote_id: uuid.UUID) -> None:
        """Commit ``expired`` in its own transaction.

        The request middleware rolls back every non-2xx response, so setting
        the status on the request session would be discarded with the 400.
        A separate short session makes the expiry durable.
        """
        session = get_session_factory()()
        try:
            quote = session.scalar(
                quote_select_for_update(quote_id)
            )
            if quote is not None and quote.status not in (
                QuoteStatus.accepted,
                QuoteStatus.declined,
            ):
                quote.status = QuoteStatus.expired
                session.commit()
        except Exception:  # pragma: no cover - best-effort durability
            session.rollback()
            logger.exception("quote_expiry_persist_failed", quote_id=str(quote_id))
        finally:
            session.close()


def quote_select_for_update(quote_id: uuid.UUID):
    """Row-locked quote SELECT used by the durable-expiry path."""
    from sqlalchemy import select

    return select(Quote).where(Quote.id == quote_id).with_for_update()


def _quote_line_from(line: dict, position: int) -> QuoteLineItem:
    return QuoteLineItem(
        product_id=line["product_id"],
        variant_id=line["variant_id"],
        description=line["description"],
        quantity=line["quantity"],
        unit_amount_minor=line["unit_amount_minor"],
        tax_rate_id=line["tax_rate_id"],
        tax_basis_points=line["tax_basis_points"],
        line_subtotal_minor=line["line_subtotal_minor"],
        discount_minor=line["discount_minor"],
        tax_minor=line["tax_minor"],
        line_total_minor=line["line_total_minor"],
        variant_label=line["variant_label"],
        variant_price_adjustment_minor=line["variant_price_adjustment_minor"],
        seats_per_unit=line["seats_per_unit"],
        seats_total=line["seats_total"],
        position=position,
    )


def _template_line_from(item: dict):
    from app.models.quotes import QuoteTemplateLineItem

    return QuoteTemplateLineItem(
        product_id=item["product_id"],
        variant_id=item.get("variant_id"),
        description=item["description"],
        quantity=item.get("quantity", 1),
        unit_amount_minor=item["unit_amount_minor"],
        tax_rate_id=item.get("tax_rate_id"),
        position=item.get("position", 0),
    )
