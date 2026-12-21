"""Subscription business logic: creation (from quotes or direct) and lifecycle.

Every status change goes through :mod:`app.core.state_machine`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from app.core.periods import add_interval
from app.core.proration import prorate_minor
from app.core.state_machine import assert_subscription_transition
from app.models.catalog import Plan, PlanStatus, Price
from app.models.invoices import Invoice
from app.models.quotes import QuoteStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.repositories.billing_repository import QuoteRepository, SubscriptionRepository
from app.repositories.catalog_repository import CatalogRepository
from app.repositories.user_repository import UserRepository
from app.schemas.billing import MoneyBreakdown, NextInvoicePreview, PlanChangePreviewOut
from app.services.billing_engine import (
    compute_amounts,
    emit_subscription_status,
    has_prior_invoice,
    issue_invoice,
    issue_proration_invoice,
)
from app.services.catalog_service import CatalogService
from app.services.discount_service import DiscountService
from app.services.document_numbers import next_document_number
from app.services.plan_changes import record_plan_change
from app.services.usage_billing import bill_open_usage
from app.services.webhooks import emit_event

SUBSCRIPTION_PREFIX = "SUB"

_LIVE_SUBSCRIPTION_CONFLICT = (
    "This customer already has a live subscription on this plan. "
    "Cancel it or change its plan instead of creating a duplicate."
)


@dataclass(frozen=True)
class _ChangeTarget:
    """Resolved destination of a plan change, including the variant delta.

    The variant is part of the sold configuration: a same-product change keeps
    the frozen variant snapshot (and its signed price adjustment), while a
    cross-product change drops it because the variant cannot belong to the new
    product. ``unit_amount_minor`` is the effective per-unit price the customer
    will be billed (base price + adjustment), not just the raw price row.
    """

    plan: Plan
    price: Price
    quantity: int
    unit_amount_minor: int
    variant_id: uuid.UUID | None
    variant_label: str | None
    variant_adjustment_minor: int
    seats_per_unit: int
    seats_total: int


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
        CatalogService.ensure_available(plan)
        CatalogService.ensure_minimum_quantity(plan, quantity)
        return plan, price

    def _resolve_variant(
        self, *, plan: Plan, variant_id: uuid.UUID | None
    ) -> int:
        """Return the unit-price adjustment for a validated variant."""
        variant = CatalogService(self._session).resolve_variant(
            product_id=plan.product_id, variant_id=variant_id
        )
        return variant.price_adjustment_minor if variant is not None else 0

    def _next_number(self) -> str:
        return next_document_number(
            self._session, name="subscription", prefix=SUBSCRIPTION_PREFIX
        )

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

    def _assert_no_live_subscription(
        self, *, customer_id: uuid.UUID, plan_id: uuid.UUID
    ) -> None:
        """Reject a second live subscription on the same plan (Phase 48).

        The partial unique index is the race-proof backstop; this check
        exists so the normal path returns a clean 409 with an actionable
        message instead of a database error.
        """
        existing = self.subscriptions.get_live_for_customer_plan(
            customer_id=customer_id, plan_id=plan_id
        )
        if existing is not None:
            raise ConflictError(
                _LIVE_SUBSCRIPTION_CONFLICT,
                details={"existing_subscription_id": str(existing.id)},
            )

    def _create_subscription(self, **fields: object) -> Subscription:
        try:
            return self.subscriptions.create(**fields)
        except IntegrityError as exc:  # concurrent duplicate: index backstop
            raise ConflictError(_LIVE_SUBSCRIPTION_CONFLICT) from exc

    def _first_invoice_if_active(
        self, subscription: Subscription, *, period_start: datetime | None
    ) -> None:
        """Prepaid model: an active subscription is invoiced at period start.

        Trialing subscriptions are not invoiced until the trial ends (the
        billing cycle handles that).
        """
        if subscription.status != SubscriptionStatus.active:
            return
        start = period_start or subscription.current_period_start
        end = subscription.current_period_end
        if start is None or end is None:
            return
        issue_invoice(
            self._session,
            subscription,
            period_start=start,
            period_end=end,
            now=utcnow(),
        )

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
        CatalogService.ensure_available(plan)
        # For a multi-line quote the recurring subscription is the line whose
        # product owns the quoted plan; a single-line quote (or a legacy row
        # without lines) falls back to the header snapshot. Using the header
        # for every quote billed a different recurring amount than the accepted
        # offer (Sprint 2 re-audit), so prefer the authoritative plan line.
        plan_line = next(
            (line for line in quote.line_items if line.product_id == plan.product_id),
            None,
        )
        quantity = plan_line.quantity if plan_line is not None else quote.quantity
        unit_amount_minor = (
            plan_line.unit_amount_minor
            if plan_line is not None
            else quote.unit_amount_minor
        )
        variant_id = plan_line.variant_id if plan_line is not None else quote.variant_id
        variant_label = (
            plan_line.variant_label if plan_line is not None else quote.variant_label
        )
        variant_adjustment = (
            plan_line.variant_price_adjustment_minor
            if plan_line is not None
            else quote.variant_price_adjustment_minor
        )
        seats_per_unit = (
            plan_line.seats_per_unit
            if plan_line is not None
            else quote.seats_per_unit
        )
        seats_total = quantity * seats_per_unit
        if variant_id is not None:
            variant = self.catalog.get_variant_for_update(variant_id)
            if variant is None:
                raise NotFoundError("Product variant not found.")
            CatalogService(self._session).assert_seat_capacity(
                variant, seats=seats_total
            )
        tax_rate_id = (
            plan_line.tax_rate_id if plan_line is not None else quote.tax_rate_id
        )
        CatalogService.ensure_minimum_quantity(plan, quantity)
        self._assert_no_live_subscription(
            customer_id=quote.customer_id, plan_id=quote.plan_id
        )

        discount_service = DiscountService(self._session)
        if quote.discount_id is not None:
            discount = discount_service.get(quote.discount_id)
            discount_service.redeemable(discount)
            discount_service.record_redemption(discount)

        now = utcnow()
        trial_ends = None
        if plan.trial_days > 0:
            trial_ends = now + timedelta(days=plan.trial_days)
        period_start = now
        period_end = add_interval(now, plan.interval_unit, plan.interval_count)
        ends_at = plan.valid_to if plan.auto_close_on_end else None
        subscription = self._create_subscription(
            number=self._next_number(),
            customer_id=quote.customer_id,
            plan_id=quote.plan_id,
            price_id=quote.price_id,
            tax_rate_id=tax_rate_id,
            discount_id=quote.discount_id,
            quote_id=quote.id,
            quantity=quantity,
            currency=quote.currency,
            unit_amount_minor=unit_amount_minor,
            variant_id=variant_id,
            variant_label=variant_label,
            variant_price_adjustment_minor=variant_adjustment,
            seats_per_unit=seats_per_unit,
            seats_total=seats_total,
            payment_terms_days=quote.payment_terms_days,
            ends_at=ends_at,
            status=SubscriptionStatus.trialing if trial_ends else SubscriptionStatus.active,
            trial_ends_at=trial_ends,
            current_period_start=period_start,
            current_period_end=period_end,
            usage_period_start=period_start,
        )
        self._emit_created(subscription)
        self._first_invoice_if_active(subscription, period_start=period_start)
        return subscription

    def create_direct(
        self,
        *,
        actor: User,
        customer_id: uuid.UUID,
        plan_id: uuid.UUID,
        price_id: uuid.UUID,
        quantity: int,
        tax_rate_id: uuid.UUID | None = None,
        discount_id: uuid.UUID | None = None,
        variant_id: uuid.UUID | None = None,
        payment_terms_days: int | None = None,
        ends_at: datetime | None = None,
    ) -> Subscription:
        """Staff-created subscription without a quote (sales-initiated)."""
        if actor.role == UserRole.customer:
            raise PermissionDeniedError("Customers cannot create subscriptions directly.")
        self._resolve_customer(customer_id)
        plan, price = self._load_plan_and_price(
            plan_id=plan_id, price_id=price_id, quantity=quantity
        )
        self._assert_no_live_subscription(customer_id=customer_id, plan_id=plan_id)
        catalog_service = CatalogService(self._session)
        variant = catalog_service.resolve_variant(
            product_id=plan.product_id, variant_id=variant_id, for_update=True
        )
        seats_per_unit = variant.seats_per_unit if variant is not None else 1
        seats_total = quantity * seats_per_unit
        if variant is not None:
            catalog_service.assert_seat_capacity(variant, seats=seats_total)
        unit_amount_minor = price.unit_amount_minor + (
            variant.price_adjustment_minor if variant is not None else 0
        )
        if unit_amount_minor <= 0:
            raise ValidationError(
                "The variant adjustment makes the unit price non-positive.",
                details={"field": "variant_id"},
            )
        tax_rate = None
        if tax_rate_id is not None:
            tax_rate = self.catalog.get_tax(tax_rate_id)
            if tax_rate is None or not tax_rate.is_active:
                raise NotFoundError("Tax rate not found.")
        if discount_id is not None:
            discount_service = DiscountService(self._session)
            discount = discount_service.get(discount_id)
            discount_service.redeemable(discount, currency=price.currency)
            discount_service.record_redemption(discount)
        if ends_at is None and plan.auto_close_on_end:
            ends_at = plan.valid_to
        now = utcnow()
        trial_ends = (
            now + timedelta(days=plan.trial_days) if plan.trial_days > 0 else None
        )
        subscription = self._create_subscription(
            number=self._next_number(),
            customer_id=customer_id,
            plan_id=plan_id,
            price_id=price_id,
            tax_rate_id=tax_rate_id,
            discount_id=discount_id,
            quantity=quantity,
            currency=price.currency,
            unit_amount_minor=unit_amount_minor,
            variant_id=variant_id,
            variant_label=variant.name if variant is not None else None,
            variant_price_adjustment_minor=(
                variant.price_adjustment_minor if variant is not None else 0
            ),
            seats_per_unit=seats_per_unit,
            seats_total=seats_total,
            payment_terms_days=payment_terms_days,
            ends_at=ends_at,
            status=SubscriptionStatus.trialing if trial_ends else SubscriptionStatus.active,
            trial_ends_at=trial_ends,
            current_period_start=now,
            current_period_end=add_interval(now, plan.interval_unit, plan.interval_count),
            usage_period_start=now,
        )
        self._emit_created(subscription)
        self._first_invoice_if_active(subscription, period_start=now)
        return subscription

    # -- Lookup -----------------------------------------------------------

    def get_subscription(
        self, subscription_id: uuid.UUID, *, actor: User, for_update: bool = False
    ) -> Subscription:
        subscription = (
            self.subscriptions.get_for_update(subscription_id)
            if for_update
            else self.subscriptions.get(subscription_id)
        )
        if subscription is None:
            raise NotFoundError("Subscription not found.")
        if actor.role == UserRole.customer and subscription.customer_id != actor.id:
            raise PermissionDeniedError("This subscription belongs to another customer.")
        return subscription

    def list_subscriptions(self, *, actor: User, customer_id: uuid.UUID | None,
                           status: SubscriptionStatus | None, limit: int, offset: int,
                           cursor: str | None = None
                           ) -> list[Subscription]:
        if actor.role == UserRole.customer:
            customer_id = actor.id
        return self.subscriptions.list_for(
            customer_id=customer_id, status=status, limit=limit, offset=offset,
            cursor=cursor,
        )

    # -- Lifecycle --------------------------------------------------------

    def _transition(self, subscription: Subscription, target: SubscriptionStatus) -> Subscription:
        assert_subscription_transition(subscription.status, target)
        previous = subscription.status
        subscription.status = target
        emit_subscription_status(self._session, subscription, previous=previous)
        return subscription

    def _emit_created(self, subscription: Subscription) -> None:
        emit_event(
            self._session,
            customer_id=subscription.customer_id,
            event_type="subscription.created",
            data={
                "subscription_id": str(subscription.id),
                "customer_id": str(subscription.customer_id),
                "plan_id": str(subscription.plan_id),
                "price_id": str(subscription.price_id),
                "status": subscription.status.value,
                "currency": subscription.currency,
                "quantity": subscription.quantity,
                "unit_amount_minor": subscription.unit_amount_minor,
                "current_period_start": (
                    subscription.current_period_start.isoformat()
                    if subscription.current_period_start
                    else None
                ),
                "current_period_end": (
                    subscription.current_period_end.isoformat()
                    if subscription.current_period_end
                    else None
                ),
                "trial_ends_at": (
                    subscription.trial_ends_at.isoformat()
                    if subscription.trial_ends_at
                    else None
                ),
            },
        )

    def cancel(self, subscription_id: uuid.UUID, *, actor: User,
               reason: str | None, at_period_end: bool = False) -> Subscription:
        """Cancel now, or schedule cancellation for the end of the period.

        Scheduled cancellation deliberately keeps the subscription live and
        does not touch ``canceled_at``: the customer paid through the period
        end. The billing cycle performs the final transition and issues no
        renewal invoice (``cancel_at_period_end``).
        """
        subscription = self.get_subscription(subscription_id, actor=actor, for_update=True)
        if at_period_end:
            if subscription.status in (
                SubscriptionStatus.canceled,
                SubscriptionStatus.expired,
            ):
                raise ConflictError("This subscription has already ended.")
            end = (
                subscription.trial_ends_at
                if subscription.status == SubscriptionStatus.trialing
                else subscription.current_period_end
            )
            if end is None:
                raise ValidationError(
                    "This subscription has no period end to cancel at; cancel immediately.",
                    details={"field": "at_period_end"},
                )
            if subscription.cancel_at_period_end:
                return subscription  # idempotent scheduling
            subscription.cancel_at_period_end = True
            subscription.canceled_reason = reason
            emit_event(
                self._session,
                customer_id=subscription.customer_id,
                event_type="subscription.cancel_scheduled",
                data={
                    "subscription_id": str(subscription.id),
                    "customer_id": str(subscription.customer_id),
                    "cancel_at": end.isoformat(),
                    "reason": reason,
                },
            )
            return subscription
        now = utcnow()
        # Reject an ended subscription *before* touching usage, so a repeated
        # cancel cannot re-bill an already-closed window.
        assert_subscription_transition(
            subscription.status, SubscriptionStatus.canceled
        )
        # Immediate cancellation closes the open usage segment at the
        # cancellation instant, so metered consumption up to now is billed in
        # arrears (Phase 68) under the plan that governed it (Phase 73).
        # Trial usage is free (Phase 76): cancelling during the trial must not
        # turn the free trial into an arrears invoice. Advancing the cursor
        # keeps the window closed even if the status is ever inspected later.
        if subscription.status == SubscriptionStatus.trialing:
            subscription.usage_period_start = now
        else:
            bill_open_usage(self._session, subscription, until=now, now=now)
        self._transition(subscription, SubscriptionStatus.canceled)
        subscription.canceled_at = now
        subscription.canceled_reason = reason
        subscription.cancel_at_period_end = False
        return subscription

    def pause(self, subscription_id: uuid.UUID, *, actor: User) -> Subscription:
        subscription = self.get_subscription(subscription_id, actor=actor, for_update=True)
        return self._transition(subscription, SubscriptionStatus.paused)

    def resume(self, subscription_id: uuid.UUID, *, actor: User) -> Subscription:
        """Reactivate a paused subscription.

        If its paid period still has time left, service simply continues. If
        the period ended while paused, a NEW period starts now and is
        invoiced now: resuming must never back-bill a window that already
        elapsed (Phase 48, found by the Billing Ops audit).
        """
        subscription = self.get_subscription(subscription_id, actor=actor, for_update=True)
        subscription = self._transition(subscription, SubscriptionStatus.active)
        now = utcnow()
        stale = (
            subscription.current_period_start is None
            or subscription.current_period_end is None
            or subscription.current_period_end <= now
        )
        if stale:
            # Close the open usage segment that ended while paused before
            # starting a new period (Phases 68 and 73). The cursor may already
            # be at the old period end because the worker closed a
            # paused-forever window; in that case this bills nothing.
            if subscription.current_period_end is not None:
                bill_open_usage(
                    self._session,
                    subscription,
                    until=subscription.current_period_end,
                    now=now,
                )
            plan = self.catalog.get_plan(subscription.plan_id)
            if plan is not None:
                subscription.current_period_start = now
                subscription.current_period_end = add_interval(
                    now, plan.interval_unit, plan.interval_count
                )
                subscription.usage_period_start = now
                self._first_invoice_if_active(subscription, period_start=now)
        return subscription

    def change_quantity(self, subscription_id: uuid.UUID, *, actor: User,
                        quantity: int) -> Subscription:
        """Reject PATCH quantity and point callers at the proration endpoint.

        Sprint 2 resolves the old two-semantics of ``PATCH`` quantity (silent
        next-renewal change vs. a prorated change): a raw quantity edit can no
        longer bypass proration and durable history. Callers must use
        ``POST /subscriptions/{id}/plan-change`` with ``quantity`` set.
        """
        if actor.role == UserRole.customer:
            raise PermissionDeniedError("Customers cannot change subscription quantity.")
        self.get_subscription(subscription_id, actor=actor)
        raise ValidationError(
            "Quantity changes must go through the plan-change endpoint so "
            "proration and history are applied.",
            details={
                "field": "quantity",
                "plan_change_endpoint": (
                    f"/api/v1/subscriptions/{subscription_id}/plan-change"
                ),
            },
        )

    def undo_cancel(self, subscription_id: uuid.UUID, *, actor: User) -> Subscription:
        """Undo a scheduled end-of-period cancellation (Sprint 2)."""
        if actor.role == UserRole.customer:
            raise PermissionDeniedError(
                "Only staff can undo a scheduled cancellation."
            )
        subscription = self.get_subscription(
            subscription_id, actor=actor, for_update=True
        )
        if not subscription.cancel_at_period_end:
            raise ConflictError("This subscription has no scheduled cancellation.")
        if subscription.status in (
            SubscriptionStatus.canceled,
            SubscriptionStatus.expired,
        ):
            raise ConflictError("This subscription has already ended.")
        subscription.cancel_at_period_end = False
        subscription.canceled_reason = None
        emit_event(
            self._session,
            customer_id=subscription.customer_id,
            event_type="subscription.cancel_undone",
            data={
                "subscription_id": str(subscription.id),
                "customer_id": str(subscription.customer_id),
            },
        )
        return subscription

    # -- Plan change with proration (DECISIONS-051) -----------------------

    def _resolve_change_target(
        self,
        subscription: Subscription,
        *,
        plan_id: uuid.UUID,
        price_id: uuid.UUID | None,
        quantity: int | None,
    ) -> _ChangeTarget:
        plan = self.catalog.get_plan(plan_id)
        if plan is None:
            raise NotFoundError("Plan not found.")
        if plan.status != PlanStatus.active:
            raise ValidationError(
                f"Plans in status {plan.status.value!r} cannot be subscribed.",
                details={"field": "plan_id"},
            )
        CatalogService.ensure_available(plan)
        target_quantity = quantity if quantity is not None else subscription.quantity
        CatalogService.ensure_minimum_quantity(plan, target_quantity)
        # The one-live-subscription-per-plan invariant also applies to plan
        # CHANGES: changing A -> B while the customer already holds a live B
        # would mint the exact duplicate the partial unique index forbids
        # (and used to surface as a 500). Phase 49.
        existing = self.subscriptions.get_live_for_customer_plan(
            customer_id=subscription.customer_id, plan_id=plan.id
        )
        if existing is not None and existing.id != subscription.id:
            raise ConflictError(
                "This customer already has a live subscription on that plan. "
                "Change or cancel that subscription first.",
                details={"existing_subscription_id": str(existing.id)},
            )
        if price_id is None:
            price = self.catalog.get_active_price(plan.id, subscription.currency)
            if price is None:
                raise NotFoundError(
                    f"This plan has no active {subscription.currency} price."
                )
        else:
            price = self.catalog.get_price(price_id)
            if price is None or price.plan_id != plan.id:
                raise NotFoundError("Price not found for this plan.")
            if price.is_archived:
                raise ValidationError(
                    "This price is archived; choose an active price.",
                    details={"field": "price_id"},
                )
            if price.currency != subscription.currency:
                raise ValidationError(
                    "Plan changes must stay in the subscription's currency.",
                    details={"field": "price_id"},
                )
        # Keep the sold variant configuration when the destination plan shares
        # the product, and clear it on a cross-product change. Ignoring the
        # adjustment here previously undercharged same-product changes and left
        # a stale snapshot on cross-product ones (Sprint 2 re-audit).
        variant_id: uuid.UUID | None = None
        variant_label: str | None = None
        variant_adjustment = 0
        seats_per_unit = 1
        if subscription.variant_id is not None:
            old_plan = self.catalog.get_plan(subscription.plan_id)
            if old_plan is not None and old_plan.product_id == plan.product_id:
                variant_id = subscription.variant_id
                variant_label = subscription.variant_label
                variant_adjustment = subscription.variant_price_adjustment_minor
                # Keep the seat terms the subscription was sold with, not the
                # variant's current catalogue value (Phase 78).
                seats_per_unit = subscription.seats_per_unit
        unit_amount_minor = price.unit_amount_minor + variant_adjustment
        if unit_amount_minor <= 0:
            raise ValidationError(
                "The variant adjustment makes the unit price non-positive.",
                details={"field": "variant_id"},
            )
        seats_total = target_quantity * seats_per_unit
        if variant_id is not None:
            variant = self.catalog.get_variant_for_update(variant_id)
            if variant is None:  # pragma: no cover - FK guarantees it
                raise NotFoundError("Product variant not found.")
            CatalogService(self._session).assert_seat_capacity(
                variant,
                seats=seats_total,
                exclude_subscription_id=subscription.id,
            )
        return _ChangeTarget(
            plan=plan,
            price=price,
            quantity=target_quantity,
            unit_amount_minor=unit_amount_minor,
            variant_id=variant_id,
            variant_label=variant_label,
            variant_adjustment_minor=variant_adjustment,
            seats_per_unit=seats_per_unit,
            seats_total=seats_total,
        )

    def _build_preview(
        self,
        subscription: Subscription,
        *,
        plan: Plan,
        price: Price,
        quantity: int,
        unit_amount_minor: int,
        now: datetime,
    ) -> PlanChangePreviewOut:
        """Compute the money a change would move, using the invoice math.

        Policy (DECISIONS-051): the change is immediate. The customer pays
        only the positive difference between the new and old plan's value
        for the remainder of the period; unused value is never refunded.

        ``unit_amount_minor`` is the effective per-unit price (base price plus
        any preserved variant adjustment), so same-product changes are priced
        exactly like the subscription they will become.
        """
        if subscription.status in (
            SubscriptionStatus.canceled,
            SubscriptionStatus.expired,
        ):
            raise ValidationError("Ended subscriptions cannot change plan.")
        if subscription.status == SubscriptionStatus.paused:
            raise ValidationError("Resume the subscription before changing plan.")
        if (
            subscription.plan_id == plan.id
            and subscription.price_id == price.id
            and subscription.quantity == quantity
        ):
            raise ConflictError("The subscription is already on this plan.")

        trialing = subscription.status == SubscriptionStatus.trialing
        period_start: datetime
        period_end: datetime
        trial_end: datetime | None = None

        if trialing:
            trial_end = subscription.trial_ends_at
            if trial_end is None:  # pragma: no cover - creation always sets it
                raise ValidationError("Trialing subscription has no trial end date.")
            period_start = subscription.current_period_start or now
            period_end = subscription.current_period_end or trial_end
            remaining = 0
            period = 0
            old_remaining = 0
            new_remaining = 0
        else:
            if subscription.current_period_start is None or subscription.current_period_end is None:
                raise ValidationError("Subscription has no billing period.")
            period_start = subscription.current_period_start
            period_end = subscription.current_period_end
            period = int((period_end - period_start).total_seconds())
            if period <= 0:  # pragma: no cover - created with a valid period
                raise ValidationError("Subscription billing period is invalid.")
            remaining = max(0, int((period_end - now).total_seconds()))
            old_subtotal = subscription.unit_amount_minor * subscription.quantity
            new_subtotal = unit_amount_minor * quantity
            old_remaining = prorate_minor(
                old_subtotal, remaining_seconds=remaining, period_seconds=period
            )
            # Each plan's remaining value is measured against its OWN
            # interval (Phase 48). Using the old period for the new plan
            # overcharged cross-interval changes badly: switching a monthly
            # plan to an equally-priced yearly one charged a whole month's
            # difference for the remaining days, instead of ~1/12 of the
            # year. The reference period starts NOW (the moment the change
            # takes effect) rather than at the old period's start: a full
            # period of the new plan is what the customer would buy today.
            # prorate_minor clamps the window to one period, so a change can
            # never invoice more than one period up front.
            new_period_start = now
            new_period_seconds = int(
                (
                    add_interval(
                        new_period_start, plan.interval_unit, plan.interval_count
                    )
                    - new_period_start
                ).total_seconds()
            )
            new_remaining = prorate_minor(
                new_subtotal,
                remaining_seconds=remaining,
                period_seconds=new_period_seconds,
            )

        charge_subtotal = max(0, new_remaining - old_remaining)
        forfeited = max(0, old_remaining - new_remaining)

        charge = compute_amounts(
            self._session, subscription, subtotal_minor=charge_subtotal
        )
        # Model the invoice this commit will create: a once-only discount
        # consumed by it must not be granted again on the next renewal.
        prior_now = has_prior_invoice(self._session, subscription.id)
        prior_after_change = prior_now or charge_subtotal > 0

        if trialing:
            assert trial_end is not None
            next_start = trial_end
        else:
            next_start = period_end
        next_end = add_interval(next_start, plan.interval_unit, plan.interval_count)
        next_due = next_start + timedelta(days=get_settings().invoice_due_days)
        new_subtotal = unit_amount_minor * quantity
        next_amounts = compute_amounts(
            self._session,
            subscription,
            subtotal_minor=new_subtotal,
            prior_invoice=prior_after_change,
        )

        return PlanChangePreviewOut(
            subscription_id=subscription.id,
            currency=subscription.currency,
            effective="immediate",
            current_plan_id=subscription.plan_id,
            current_price_id=subscription.price_id,
            current_unit_amount_minor=subscription.unit_amount_minor,
            current_quantity=subscription.quantity,
            new_plan_id=plan.id,
            new_price_id=price.id,
            new_unit_amount_minor=unit_amount_minor,
            new_quantity=quantity,
            period_start=period_start,
            period_end=period_end,
            remaining_seconds=remaining,
            period_seconds=period,
            old_remaining_value_minor=old_remaining,
            new_remaining_value_minor=new_remaining,
            charge_today=MoneyBreakdown(
                subtotal_minor=charge.subtotal_minor,
                discount_minor=charge.discount_minor,
                tax_minor=charge.tax_minor,
                total_minor=charge.total_minor,
            ),
            credit_forfeited_minor=forfeited,
            next_invoice=NextInvoicePreview(
                period_start=next_start,
                period_end=next_end,
                due_date=next_due,
                subtotal_minor=next_amounts.subtotal_minor,
                discount_minor=next_amounts.discount_minor,
                tax_minor=next_amounts.tax_minor,
                total_minor=next_amounts.total_minor,
            ),
        )

    def preview_plan_change(
        self,
        subscription_id: uuid.UUID,
        *,
        actor: User,
        plan_id: uuid.UUID,
        price_id: uuid.UUID | None,
        quantity: int | None,
    ) -> PlanChangePreviewOut:
        subscription = self.get_subscription(subscription_id, actor=actor)
        target = self._resolve_change_target(
            subscription, plan_id=plan_id, price_id=price_id, quantity=quantity
        )
        return self._build_preview(
            subscription,
            plan=target.plan,
            price=target.price,
            quantity=target.quantity,
            unit_amount_minor=target.unit_amount_minor,
            now=utcnow(),
        )

    def change_plan(
        self,
        subscription_id: uuid.UUID,
        *,
        actor: User,
        plan_id: uuid.UUID,
        price_id: uuid.UUID | None,
        quantity: int | None,
    ) -> tuple[Subscription, Invoice | None, PlanChangePreviewOut]:
        """Apply a plan change now and invoice the positive difference.

        Owners may change their own subscription (self-service); staff may
        change any. Customers must be current: past-due accounts must pay
        their open invoices first (DECISIONS-052).
        """
        subscription = self.get_subscription(
            subscription_id, actor=actor, for_update=True
        )
        if actor.role == UserRole.customer:
            if subscription.status == SubscriptionStatus.past_due:
                raise ValidationError(
                    "Pay your open invoices before changing plans.",
                    details={"field": "status"},
                )
            if subscription.status not in (
                SubscriptionStatus.active,
                SubscriptionStatus.trialing,
            ):
                raise ValidationError(
                    "This subscription cannot change plan right now.",
                    details={"field": "status"},
                )
        target = self._resolve_change_target(
            subscription, plan_id=plan_id, price_id=price_id, quantity=quantity
        )
        plan, price, new_quantity = (
            target.plan,
            target.price,
            target.quantity,
        )
        now = utcnow()
        preview = self._build_preview(
            subscription,
            plan=plan,
            price=price,
            quantity=new_quantity,
            unit_amount_minor=target.unit_amount_minor,
            now=now,
        )
        old_plan = self.catalog.get_plan(subscription.plan_id)
        assert old_plan is not None  # FK guarantees it; narrows the type
        old_price_id = subscription.price_id
        old_unit_amount_minor = subscription.unit_amount_minor
        old_quantity = subscription.quantity
        invoice = None
        # Close the old-plan usage segment at the change instant, under the
        # old plan (Phase 73). Without this the old plan's prices were never
        # applied and the whole period was later billed under the new plan.
        # A trialing subscription has no metered arrears in the prepaid model.
        if subscription.status != SubscriptionStatus.trialing:
            bill_open_usage(self._session, subscription, until=now, now=now)
        # Apply the new plan BEFORE the proration invoice is issued (Phase 76).
        # The invoice snapshot reads the subscription's live plan/price/
        # quantity, so issuing first froze the OLD plan on a document that
        # covers the NEW plan's prorated charge. Usage has already been billed
        # under the old plan above, so the snapshot is the only reader left.
        subscription.plan_id = plan.id
        subscription.price_id = price.id
        subscription.unit_amount_minor = target.unit_amount_minor
        subscription.quantity = new_quantity
        # Carry the resolved variant snapshot so the billed amount and the
        # stored subscription stay consistent (cleared on cross-product).
        subscription.variant_id = target.variant_id
        subscription.variant_label = target.variant_label
        subscription.variant_price_adjustment_minor = (
            target.variant_adjustment_minor
        )
        subscription.seats_per_unit = target.seats_per_unit
        subscription.seats_total = target.seats_total
        if preview.charge_today.subtotal_minor > 0:
            invoice = issue_proration_invoice(
                self._session,
                subscription,
                charge_subtotal_minor=preview.charge_today.subtotal_minor,
                period_start=now,
                period_end=preview.period_end,
                now=now,
                description=(
                    f"Prorated plan change: {old_plan.name} -> {plan.name} "
                    f"({preview.remaining_seconds // 3600}h remaining)"
                ),
            )
        # Durable history: written unconditionally, unlike the webhook event,
        # which is skipped when the customer has no endpoint (Phase 66).
        record_plan_change(
            self._session,
            subscription=subscription,
            old_plan=old_plan,
            old_price_id=old_price_id,
            old_unit_amount_minor=old_unit_amount_minor,
            old_quantity=old_quantity,
            new_plan=plan,
            new_price=price,
            new_quantity=new_quantity,
            new_unit_amount_minor=target.unit_amount_minor,
            proration_invoice=invoice,
            actor_id=actor.id,
        )
        try:
            # The service pre-check is not atomic: two concurrent changes of
            # DIFFERENT subscriptions onto the same plan can both pass it.
            # Flush here so the index violation becomes a clean 409 instead
            # of a 500 raised later by the commit middleware (Phase 49).
            self._session.flush()
        except IntegrityError as exc:
            raise ConflictError(
                "This customer already has a live subscription on that plan. "
                "Change or cancel that subscription first."
            ) from exc
        emit_event(
            self._session,
            customer_id=subscription.customer_id,
            event_type="subscription.plan_changed",
            data={
                "subscription_id": str(subscription.id),
                "customer_id": str(subscription.customer_id),
                "from_plan_id": str(old_plan.id) if old_plan is not None else None,
                "to_plan_id": str(plan.id),
                "to_price_id": str(price.id),
                "quantity": new_quantity,
                "currency": subscription.currency,
                "proration_invoice_id": str(invoice.id) if invoice is not None else None,
                "charge_today_minor": preview.charge_today.total_minor,
            },
        )
        return subscription, invoice, preview

    def activate_trial_end(self, subscription_id: uuid.UUID) -> Subscription:
        """Trial finished: move to active (used by the Phase 4 worker)."""
        subscription = self.subscriptions.get(subscription_id)
        if subscription is None:
            raise NotFoundError("Subscription not found.")
        return self._transition(subscription, SubscriptionStatus.active)
