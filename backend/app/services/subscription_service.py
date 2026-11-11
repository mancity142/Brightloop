"""Subscription business logic: creation (from quotes or direct) and lifecycle.

Every status change goes through :mod:`app.core.state_machine`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.core.errors import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from app.core.periods import add_interval
from app.core.state_machine import assert_subscription_transition
from app.models.catalog import Plan, PlanStatus, Price
from app.models.quotes import QuoteStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.repositories.billing_repository import QuoteRepository, SubscriptionRepository
from app.repositories.catalog_repository import CatalogRepository
from app.repositories.user_repository import UserRepository


class SubscriptionService:
    def __init__(self, session) -> None:
        self._session = session
        self.subscriptions = SubscriptionRepository(session)
        self.quotes = QuoteRepository(session)
        self.catalog = CatalogRepository(session)
        self.users = UserRepository(session)

    # -- Creation ---------------------------------------------------------

    def _load_plan_and_price(
        self, *, plan_id: uuid.UUID, price_id: uuid.UUID, quantity: int
    ) -> tuple[Plan, Price]:
        plan = self.catalog.get_plan(plan_id)
        if plan is None:
            raise NotFoundError("Plan not found.")
        price = self.catalog.get_price(price_id)
        if price is None or price.plan_id != plan_id:
            raise NotFoundError("Price not found for this plan.")
        if price.is_archived:
            raise ValidationError(
                "This price is archived; subscribe on an active price.",
                details={"field": "price_id"},
            )
        if plan.status != PlanStatus.active:
            raise ValidationError(
                f"Plans in status {plan.status.value!r} cannot be subscribed.",
                details={"field": "plan_id"},
            )
        return plan, price

    def _resolve_customer(self, customer_id: uuid.UUID) -> User:
        customer = self.users.get_by_id(customer_id)
        if customer is None or not customer.is_active:
            raise NotFoundError("Customer not found.")
        if customer.role != UserRole.customer:
            raise ValidationError(
                "Subscriptions can only belong to customer accounts.",
                details={"field": "customer_id"},
            )
        return customer

    def create_from_quote(self, *, actor: User, quote_id: uuid.UUID) -> Subscription:
        quote = self.quotes.get(quote_id)
        if quote is None:
            raise NotFoundError("Quote not found.")
        if actor.role == UserRole.customer and quote.customer_id != actor.id:
            raise PermissionDeniedError("This quote belongs to another customer.")
        if quote.status != QuoteStatus.accepted:
            raise ValidationError(
                "Only accepted quotes can create subscriptions.",
                details={"field": "quote_id"},
            )
        existing = self.subscriptions.get_by_quote(quote.id)
        if existing is not None:
            raise ConflictError("A subscription already exists for this quote.")

        plan = self.catalog.get_plan(quote.plan_id)
        assert plan is not None  # quote creation guarantees it

        now = datetime.now(UTC)
        trial_ends = None
        if plan.trial_days > 0:
            trial_ends = now + timedelta(days=plan.trial_days)
        period_start = now
        period_end = add_interval(now, plan.interval_unit, plan.interval_count)
        return self.subscriptions.create(
            customer_id=quote.customer_id,
            plan_id=quote.plan_id,
            price_id=quote.price_id,
            quote_id=quote.id,
            quantity=quote.quantity,
            currency=quote.currency,
            unit_amount_minor=quote.unit_amount_minor,
            status=SubscriptionStatus.trialing if trial_ends else SubscriptionStatus.active,
            trial_ends_at=trial_ends,
            current_period_start=period_start,
            current_period_end=period_end,
        )

    def create_direct(
        self,
        *,
        actor: User,
        customer_id: uuid.UUID,
        plan_id: uuid.UUID,
        price_id: uuid.UUID,
        quantity: int,
    ) -> Subscription:
        """Staff-created subscription without a quote (sales-initiated)."""
        if actor.role == UserRole.customer:
            raise PermissionDeniedError("Customers cannot create subscriptions directly.")
        self._resolve_customer(customer_id)
        plan, price = self._load_plan_and_price(
            plan_id=plan_id, price_id=price_id, quantity=quantity
        )
        now = datetime.now(UTC)
        trial_ends = (
            now + timedelta(days=plan.trial_days) if plan.trial_days > 0 else None
        )
        return self.subscriptions.create(
            customer_id=customer_id,
            plan_id=plan_id,
            price_id=price_id,
            quantity=quantity,
            currency=price.currency,
            unit_amount_minor=price.unit_amount_minor,
            status=SubscriptionStatus.trialing if trial_ends else SubscriptionStatus.active,
            trial_ends_at=trial_ends,
            current_period_start=now,
            current_period_end=add_interval(now, plan.interval_unit, plan.interval_count),
        )

    # -- Lookup -----------------------------------------------------------

    def get_subscription(self, subscription_id: uuid.UUID, *, actor: User) -> Subscription:
        subscription = self.subscriptions.get(subscription_id)
        if subscription is None:
            raise NotFoundError("Subscription not found.")
        if actor.role == UserRole.customer and subscription.customer_id != actor.id:
            raise PermissionDeniedError("This subscription belongs to another customer.")
        return subscription

    def list_subscriptions(self, *, actor: User, customer_id: uuid.UUID | None,
                           status: SubscriptionStatus | None, limit: int, offset: int
                           ) -> list[Subscription]:
        if actor.role == UserRole.customer:
            customer_id = actor.id
        return self.subscriptions.list_for(
            customer_id=customer_id, status=status, limit=limit, offset=offset
        )

    # -- Lifecycle --------------------------------------------------------

    def _transition(self, subscription: Subscription, target: SubscriptionStatus) -> Subscription:
        assert_subscription_transition(subscription.status, target)
        subscription.status = target
        return subscription

    def cancel(self, subscription_id: uuid.UUID, *, actor: User,
               reason: str | None) -> Subscription:
        subscription = self.get_subscription(subscription_id, actor=actor)
        self._transition(subscription, SubscriptionStatus.canceled)
        subscription.canceled_at = datetime.now(UTC)
        subscription.canceled_reason = reason
        return subscription

    def pause(self, subscription_id: uuid.UUID, *, actor: User) -> Subscription:
        subscription = self.get_subscription(subscription_id, actor=actor)
        return self._transition(subscription, SubscriptionStatus.paused)

    def resume(self, subscription_id: uuid.UUID, *, actor: User) -> Subscription:
        subscription = self.get_subscription(subscription_id, actor=actor)
        return self._transition(subscription, SubscriptionStatus.active)

    def activate_trial_end(self, subscription_id: uuid.UUID) -> Subscription:
        """Trial finished: move to active (used by the Phase 4 worker)."""
        subscription = self.subscriptions.get(subscription_id)
        if subscription is None:
            raise NotFoundError("Subscription not found.")
        return self._transition(subscription, SubscriptionStatus.active)
