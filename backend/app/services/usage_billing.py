"""Usage-based pricing: estimate, invoice and idempotency (Phase 68).

Fixed plan fees are prepaid at the start of a period. Metered usage is only
knowable when the period closes, so it is billed **in arrears**: at renewal, at
a scheduled cancellation, at an immediate cancellation (for the elapsed part of
the period), when a plan changes, when a paused period elapses, and when a
paused subscription resumes after its period. Phase 73 adds a cursor
(``subscription.usage_period_start``) so each of those events closes exactly
one non-overlapping segment and the segment is priced under the plan that
governed it.

The pricing policy is deliberately simple and stated in the response:

- one :class:`~app.models.catalog.UsagePrice` per plan/currency/metric, with a
  per-period free ``included_quantity``;
- the price in force at the *start* of the usage segment governs that segment,
  so a mid-segment price change applies from the next segment;
- ``amount = max(0, quantity - included) * unit_amount_minor`` in integer minor
  units, with no rounding;
- only positive billable amounts produce a line and a charge.

Idempotency is a database constraint, not a convention: one
``usage_charges`` row per ``(subscription, metric, period_start, period_end)``
and the renewal path already holds a row lock on the subscription. A second
run for the same window therefore bills nothing. The cursor is advanced in the
same transaction as the charge, so a segment that produced no billable amount
is still closed and cannot be counted again.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.errors import NotFoundError, PermissionDeniedError
from app.models.catalog import UsagePrice
from app.models.invoices import Invoice
from app.models.subscriptions import Subscription
from app.models.usage import UsageEvent
from app.models.usage_billing import UsageCharge
from app.models.user import User, UserRole
from app.services.billing_engine import (
    InvoiceLineSpec,
    compute_amounts,
    write_invoice,
)


@dataclass(frozen=True)
class UsageBillingResult:
    invoice: Invoice | None
    charges: int
    already_billed: bool = False


@dataclass(frozen=True)
class UsageEstimateLine:
    metric_key: str
    quantity: int
    included_quantity: int
    billable_quantity: int
    unit_amount_minor: int | None
    estimated_amount_minor: int | None
    priced: bool


@dataclass(frozen=True)
class UsageEstimate:
    subscription_id: uuid.UUID
    currency: str
    period_start: datetime
    period_end: datetime | None
    as_of: datetime
    lines: list[UsageEstimateLine] = field(default_factory=list)
    estimated_subtotal_minor: int = 0

    @property
    def unpriced_metrics(self) -> list[str]:
        return [line.metric_key for line in self.lines if not line.priced]


def _authorized_subscription(
    session: Session, subscription_id: uuid.UUID, *, actor: User
) -> Subscription:
    subscription = session.get(Subscription, subscription_id)
    if subscription is None:
        raise NotFoundError("Subscription not found.")
    if actor.role == UserRole.customer and subscription.customer_id != actor.id:
        raise PermissionDeniedError("This subscription belongs to another customer.")
    return subscription


def resolve_usage_price(
    session: Session,
    *,
    plan_id: uuid.UUID,
    currency: str,
    metric_key: str,
    effective_at: datetime,
) -> UsagePrice | None:
    """The price in force at ``effective_at``, or ``None``.

    A price created after the period started does not govern that period; an
    archived price still governs periods that started before it was archived.
    """
    return session.scalar(
        select(UsagePrice)
        .where(
            UsagePrice.plan_id == plan_id,
            UsagePrice.currency == currency,
            UsagePrice.metric_key == metric_key,
            UsagePrice.created_at <= effective_at,
            or_(
                UsagePrice.archived_at.is_(None),
                UsagePrice.archived_at > effective_at,
            ),
        )
        .order_by(UsagePrice.created_at.desc())
        .limit(1)
    )


def _usage_totals(
    session: Session,
    *,
    subscription_id: uuid.UUID,
    period_start: datetime,
    period_end: datetime,
) -> list[tuple[str, int]]:
    rows = session.execute(
        select(UsageEvent.metric_key, func.sum(UsageEvent.quantity))
        .where(
            UsageEvent.subscription_id == subscription_id,
            UsageEvent.occurred_at >= period_start,
            # Half-open: the next period owns the boundary instant, so no
            # event can be counted by two consecutive windows.
            UsageEvent.occurred_at < period_end,
        )
        .group_by(UsageEvent.metric_key)
        .order_by(UsageEvent.metric_key)
    ).all()
    return [(key, int(total or 0)) for key, total in rows]


def _window_already_billed(
    session: Session,
    *,
    subscription_id: uuid.UUID,
    period_start: datetime,
    period_end: datetime,
) -> bool:
    return (
        session.scalar(
            select(func.count())
            .select_from(UsageCharge)
            .where(
                UsageCharge.subscription_id == subscription_id,
                UsageCharge.period_start == period_start,
                UsageCharge.period_end == period_end,
            )
        )
        or 0
    ) > 0


def open_usage_start(subscription: Subscription) -> datetime | None:
    """First instant of this subscription's not-yet-billed metered usage.

    ``usage_period_start`` is the cursor Phase 73 wrote; older rows and
    hand-built test rows fall back to the current period start or creation
    time, which is exactly the window the pre-Phase-73 code billed.
    """
    return (
        subscription.usage_period_start
        or subscription.current_period_start
        or subscription.created_at
    )


def bill_usage_period(
    session: Session,
    subscription: Subscription,
    *,
    period_start: datetime,
    period_end: datetime,
    now: datetime | None = None,
) -> UsageBillingResult:
    """Price and invoice one closed usage window, exactly once.

    Returns an empty result when there is no usage, no price, only free-tier
    usage, or the window was already billed. The caller owns the transaction.
    """
    if period_end <= period_start:
        return UsageBillingResult(invoice=None, charges=0)
    if _window_already_billed(
        session,
        subscription_id=subscription.id,
        period_start=period_start,
        period_end=period_end,
    ):
        return UsageBillingResult(invoice=None, charges=0, already_billed=True)

    lines: list[InvoiceLineSpec] = []
    charges: list[dict[str, object]] = []
    for metric_key, quantity in _usage_totals(
        session,
        subscription_id=subscription.id,
        period_start=period_start,
        period_end=period_end,
    ):
        price = resolve_usage_price(
            session,
            plan_id=subscription.plan_id,
            currency=subscription.currency,
            metric_key=metric_key,
            effective_at=period_start,
        )
        if price is None:
            # No price means no basis to charge; never invent one.
            continue
        billable = quantity - price.included_quantity
        if billable <= 0:
            continue
        amount = billable * price.unit_amount_minor
        lines.append(
            InvoiceLineSpec(
                description=f"{metric_key} metered usage",
                quantity=billable,
                unit_amount_minor=price.unit_amount_minor,
                amount_minor=amount,
                metric_key=metric_key,
            )
        )
        charges.append(
            {
                "subscription_id": subscription.id,
                "usage_price_id": price.id,
                "metric_key": metric_key,
                "period_start": period_start,
                "period_end": period_end,
                "quantity": quantity,
                "included_quantity": price.included_quantity,
                "billable_quantity": billable,
                "unit_amount_minor": price.unit_amount_minor,
                "amount_minor": amount,
            }
        )

    if not lines:
        return UsageBillingResult(invoice=None, charges=0)

    subtotal = sum(line.amount_minor for line in lines)
    amounts = compute_amounts(session, subscription, subtotal_minor=subtotal)
    invoice = write_invoice(
        session,
        subscription,
        amounts=amounts,
        period_start=period_start,
        period_end=period_end,
        now=now or utcnow(),
        description="Metered usage",
        quantity=1,
        unit_amount_minor=subtotal,
        kind="usage",
        lines=lines,
    )
    for charge in charges:
        session.add(UsageCharge(invoice_id=invoice.id, **charge))
    session.flush()
    return UsageBillingResult(invoice=invoice, charges=len(charges))


def bill_open_usage(
    session: Session,
    subscription: Subscription,
    *,
    until: datetime,
    now: datetime | None = None,
) -> UsageBillingResult:
    """Price and invoice the open usage segment up to ``until``, exactly once.

    The segment starts at the subscription's cursor and is priced under the
    plan currently on the subscription, so callers must invoke this *before*
    changing the plan. The cursor advances to ``until`` even when the segment
    had no billable usage, which is what makes plan changes, renewals and
    cancellations non-overlapping: the next segment can never include an
    instant that was already closed.

    The caller owns the transaction.
    """
    start = open_usage_start(subscription)
    if start is None or until <= start:
        return UsageBillingResult(invoice=None, charges=0)
    result = bill_usage_period(
        session,
        subscription,
        period_start=start,
        period_end=until,
        now=now,
    )
    subscription.usage_period_start = until
    return result


def estimate_current_period(
    session: Session,
    subscription_id: uuid.UUID,
    *,
    actor: User,
    now: datetime | None = None,
) -> UsageEstimate:
    """Project the current, not-yet-billed usage at the price in force.

    The estimate is a subtotal: discounts and tax are applied only when the
    real invoice is issued, because both can depend on the invoice itself.
    Unpriced metrics are returned explicitly rather than dropped.
    """
    subscription = _authorized_subscription(session, subscription_id, actor=actor)
    as_of = now or utcnow()
    start = open_usage_start(subscription) or subscription.created_at
    end = subscription.current_period_end
    lines: list[UsageEstimateLine] = []
    total = 0
    for metric_key, quantity in _usage_totals(
        session,
        subscription_id=subscription.id,
        period_start=start,
        period_end=as_of,
    ):
        price = resolve_usage_price(
            session,
            plan_id=subscription.plan_id,
            currency=subscription.currency,
            metric_key=metric_key,
            effective_at=start,
        )
        if price is None:
            lines.append(
                UsageEstimateLine(
                    metric_key=metric_key,
                    quantity=quantity,
                    included_quantity=0,
                    billable_quantity=quantity,
                    unit_amount_minor=None,
                    estimated_amount_minor=None,
                    priced=False,
                )
            )
            continue
        billable = max(0, quantity - price.included_quantity)
        amount = billable * price.unit_amount_minor
        total += amount
        lines.append(
            UsageEstimateLine(
                metric_key=metric_key,
                quantity=quantity,
                included_quantity=price.included_quantity,
                billable_quantity=billable,
                unit_amount_minor=price.unit_amount_minor,
                estimated_amount_minor=amount,
                priced=True,
            )
        )
    return UsageEstimate(
        subscription_id=subscription.id,
        currency=subscription.currency,
        period_start=start,
        period_end=end,
        as_of=as_of,
        lines=lines,
        estimated_subtotal_minor=total,
    )


__all__ = [
    "UsageBillingResult",
    "UsageEstimate",
    "UsageEstimateLine",
    "bill_open_usage",
    "bill_usage_period",
    "estimate_current_period",
    "open_usage_start",
    "resolve_usage_price",
]
