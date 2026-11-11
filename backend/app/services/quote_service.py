"""Quote business logic: build priced offers, send/accept/decline.

Totals are always computed server-side from the referenced price row; client
input can never inject amounts (no floats for money - DECISIONS-003).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.core.errors import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from app.core.money import round_half_up
from app.core.state_machine import assert_quote_transition
from app.models.catalog import PlanStatus
from app.models.quotes import Quote, QuoteStatus
from app.models.user import User, UserRole
from app.repositories.billing_repository import QuoteRepository, SubscriptionRepository
from app.repositories.catalog_repository import CatalogRepository
from app.repositories.user_repository import UserRepository
from app.services.discount_service import DiscountService, compute_discount_minor


class QuoteService:
    def __init__(self, session) -> None:
        self._session = session
        self.quotes = QuoteRepository(session)
        self.subscriptions = SubscriptionRepository(session)
        self.catalog = CatalogRepository(session)
        self.users = UserRepository(session)
        self._discount_service = DiscountService(session)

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
        expires_in_days: int,
        notes: str | None,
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

        subtotal_minor = price.unit_amount_minor * quantity
        discount_minor = (
            compute_discount_minor(discount, subtotal_minor=subtotal_minor,
                                   has_prior_invoice=False)
            if discount
            else 0
        )
        net_minor = subtotal_minor - discount_minor
        tax_minor = round_half_up(net_minor, tax_rate.basis_points) if tax_rate else 0
        total_minor = net_minor + tax_minor

        return self.quotes.create(
            customer_id=customer_id,
            created_by_id=actor.id,
            plan_id=plan_id,
            price_id=price_id,
            discount_id=discount_id,
            tax_rate_id=tax_rate_id,
            quantity=quantity,
            status=QuoteStatus.draft,
            currency=price.currency,
            unit_amount_minor=price.unit_amount_minor,
            subtotal_minor=subtotal_minor,
            discount_minor=discount_minor,
            tax_minor=tax_minor,
            total_minor=total_minor,
            notes=notes,
            expires_at=datetime.now(UTC) + timedelta(days=expires_in_days),
        )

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
            quote.expires_at = datetime.now(UTC) + timedelta(days=30)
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
        now = datetime.now(UTC)
        if quote.expires_at is not None and quote.expires_at <= now:
            quote.status = QuoteStatus.expired
            raise ValidationError("This quote has expired.")
        quote.status = QuoteStatus.accepted
        quote.accepted_at = now
        return quote
