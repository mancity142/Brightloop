"""Record and read committed subscription plan changes (Phase 66).

The write happens in the same transaction as the plan change itself, so a
rolled-back change cannot leave a history row and a committed change cannot
miss one. Normalisation to a monthly amount is shared with the analytics and
forecast code so every surface agrees on what an upgrade is worth.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.catalog import Plan, Price
from app.models.invoices import Invoice
from app.models.plan_changes import PlanChangeKind, SubscriptionPlanChange
from app.models.subscriptions import Subscription
from app.services.analytics_service import normalize_to_month


def _monthly_minor(
    *, unit_amount_minor: int, quantity: int, plan: Plan
) -> int:
    return normalize_to_month(
        unit_amount_minor * quantity, plan.interval_unit.value
    )


def record_plan_change(
    session: Session,
    *,
    subscription: Subscription,
    old_plan: Plan,
    old_price_id: uuid.UUID,
    old_unit_amount_minor: int,
    old_quantity: int,
    new_plan: Plan,
    new_price: Price,
    new_quantity: int,
    new_unit_amount_minor: int,
    proration_invoice: Invoice | None,
    actor_id: uuid.UUID | None,
) -> SubscriptionPlanChange:
    """Append one immutable history row for a committed plan change."""
    from_month = _monthly_minor(
        unit_amount_minor=old_unit_amount_minor,
        quantity=old_quantity,
        plan=old_plan,
    )
    to_month = _monthly_minor(
        unit_amount_minor=new_unit_amount_minor,
        quantity=new_quantity,
        plan=new_plan,
    )
    delta = to_month - from_month
    if delta > 0:
        kind = PlanChangeKind.upgrade
    elif delta < 0:
        kind = PlanChangeKind.downgrade
    else:
        kind = PlanChangeKind.lateral

    change = SubscriptionPlanChange(
        subscription_id=subscription.id,
        customer_id=subscription.customer_id,
        from_plan_id=old_plan.id,
        from_price_id=old_price_id,
        to_plan_id=new_plan.id,
        to_price_id=new_price.id,
        from_unit_amount_minor=old_unit_amount_minor,
        from_quantity=old_quantity,
        to_unit_amount_minor=new_unit_amount_minor,
        to_quantity=new_quantity,
        currency=subscription.currency,
        mrr_delta_minor=delta,
        change_kind=kind,
        proration_invoice_id=(
            proration_invoice.id if proration_invoice is not None else None
        ),
        actor_id=actor_id,
    )
    session.add(change)
    return change


def list_plan_changes(
    session: Session, subscription_id: uuid.UUID
) -> list[SubscriptionPlanChange]:
    return list(
        session.scalars(
            select(SubscriptionPlanChange)
            .where(SubscriptionPlanChange.subscription_id == subscription_id)
            .order_by(SubscriptionPlanChange.created_at, SubscriptionPlanChange.id)
        ).all()
    )


__all__ = ["list_plan_changes", "record_plan_change"]
