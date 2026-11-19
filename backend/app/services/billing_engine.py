"""Billing engine: invoice issuance and the periodic billing cycle.

Model: invoices are issued at the START of each billing period (prepaid).

``run_billing_cycle`` performs, in one transaction:
1. Trial end: trialing subscriptions past their trial end -> active, period
   set, first invoice issued.
2. Renewals: active subscriptions whose current period ended -> next period
   starts, renewal invoice issued.
3. Past-due: subscriptions with an open invoice past its due date -> past_due.

The cycle is idempotent per subscription state: advancing a period writes the
new ``current_period_end`` in the same transaction, so a second run for the
same moment issues nothing.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError, PermissionDeniedError
from app.core.money import round_half_up
from app.core.periods import add_interval
from app.core.state_machine import assert_subscription_transition
from app.models.catalog import Plan
from app.models.discounts import Discount
from app.models.invoices import DocumentCounter, Invoice, InvoiceLineItem, InvoiceStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import UserRole
from app.repositories.catalog_repository import CatalogRepository
from app.services.discount_service import compute_discount_minor

logger = structlog.get_logger(__name__)

INVOICE_PREFIX = "INV"


@dataclass
class BillingRunStats:
    trials_activated: int = 0
    renewal_invoices: int = 0
    first_invoices: int = 0
    past_due_marked: int = 0
    numbers: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "trials_activated": self.trials_activated,
            "renewal_invoices": self.renewal_invoices,
            "first_invoices": self.first_invoices,
            "past_due_marked": self.past_due_marked,
            "invoices": list(self.numbers),
        }


def next_invoice_number(session: Session) -> str:
    """Sequential document number, guarded by a row lock on the counter."""
    counter = session.scalar(
        select(DocumentCounter).where(DocumentCounter.name == "invoice").with_for_update()
    )
    if counter is None:
        counter = DocumentCounter(name="invoice", value=0)
        session.add(counter)
        session.flush()
    counter.value += 1
    return f"{INVOICE_PREFIX}-{counter.value:06d}"


def has_other_overdue_invoice(
    session: Session,
    *,
    subscription_id: uuid.UUID,
    exclude_invoice_id: uuid.UUID,
    now: datetime | None = None,
) -> bool:
    """True when the subscription still has another open, overdue invoice.

    ``past_due`` describes the subscription, not one invoice: settling or
    voiding a single invoice must not clear it while another overdue
    invoice remains (Phase 49). The caller passes the invoice it just
    settled/voided so only the *others* are counted.
    """
    now = now or datetime.now(UTC)
    count = session.scalar(
        select(func.count())
        .select_from(Invoice)
        .where(
            Invoice.subscription_id == subscription_id,
            Invoice.id != exclude_invoice_id,
            Invoice.status == InvoiceStatus.open,
            Invoice.due_date < now,
        )
    )
    return bool(count)


def _period_description(plan: Plan) -> str:
    unit = plan.interval_unit.value
    if plan.interval_count == 1:
        return f"{plan.name} - monthly" if unit == "month" else f"{plan.name} - per {unit}"
    return f"{plan.name} - every {plan.interval_count} {unit}s"


@dataclass(frozen=True)
class InvoiceAmounts:
    """Money breakdown for one invoice: the single path for discounts/tax.

    Both real invoice issuance and the proration preview go through
    :func:`compute_amounts`, so a preview can never disagree with the
    invoice that follows it.
    """

    subtotal_minor: int
    discount_minor: int
    tax_minor: int
    total_minor: int


def has_prior_invoice(session: Session, subscription_id: uuid.UUID) -> bool:
    """Whether any non-void invoice exists for the subscription."""
    count = session.scalar(
        select(func.count()).select_from(Invoice).where(
            Invoice.subscription_id == subscription_id,
            Invoice.status != InvoiceStatus.void,
        )
    ) or 0
    return int(count) > 0


def compute_amounts(
    session: Session,
    subscription: Subscription,
    *,
    subtotal_minor: int,
    prior_invoice: bool | None = None,
) -> InvoiceAmounts:
    """Discount + tax for a subtotal. ``prior_invoice`` lets previews
    model the invoice that the commit itself will create."""
    discount_minor = 0
    if subscription.discount_id is not None:
        discount = session.get(Discount, subscription.discount_id)
        if discount is not None:
            if prior_invoice is None:
                prior_invoice = has_prior_invoice(session, subscription.id)
            discount_minor = compute_discount_minor(
                discount,
                subtotal_minor=subtotal_minor,
                has_prior_invoice=prior_invoice,
            )
    net_minor = subtotal_minor - discount_minor

    tax_minor = 0
    if subscription.tax_rate_id is not None:
        catalog = CatalogRepository(session)
        tax_rate = catalog.get_tax(subscription.tax_rate_id)
        if tax_rate is not None and tax_rate.is_active:
            tax_minor = round_half_up(net_minor, tax_rate.basis_points)
    return InvoiceAmounts(
        subtotal_minor=subtotal_minor,
        discount_minor=discount_minor,
        tax_minor=tax_minor,
        total_minor=net_minor + tax_minor,
    )


def write_invoice(
    session: Session,
    subscription: Subscription,
    *,
    amounts: InvoiceAmounts,
    period_start: datetime,
    period_end: datetime,
    now: datetime,
    description: str,
    quantity: int,
    unit_amount_minor: int,
) -> Invoice:
    """Persist an open invoice plus its single line item."""
    invoice = Invoice(
        number=next_invoice_number(session),
        subscription_id=subscription.id,
        customer_id=subscription.customer_id,
        currency=subscription.currency,
        period_start=period_start,
        period_end=period_end,
        subtotal_minor=amounts.subtotal_minor,
        discount_minor=amounts.discount_minor,
        tax_minor=amounts.tax_minor,
        total_minor=amounts.total_minor,
        amount_paid_minor=0,
        status=InvoiceStatus.open,
        issued_at=now,
        due_date=now + timedelta(days=get_settings().invoice_due_days),
    )
    session.add(invoice)
    session.flush()
    session.add(
        InvoiceLineItem(
            invoice_id=invoice.id,
            description=description,
            quantity=quantity,
            unit_amount_minor=unit_amount_minor,
            amount_minor=amounts.subtotal_minor,
        )
    )
    session.flush()
    return invoice


def issue_invoice(
    session: Session,
    subscription: Subscription,
    *,
    period_start: datetime,
    period_end: datetime,
    now: datetime,
) -> Invoice:
    """Create an open invoice for one billing period of ``subscription``."""
    catalog = CatalogRepository(session)
    plan = catalog.get_plan(subscription.plan_id)
    if plan is None:  # pragma: no cover - subscription always references a plan
        raise NotFoundError("Plan not found for subscription.")

    subtotal_minor = subscription.unit_amount_minor * subscription.quantity
    amounts = compute_amounts(session, subscription, subtotal_minor=subtotal_minor)
    return write_invoice(
        session,
        subscription,
        amounts=amounts,
        period_start=period_start,
        period_end=period_end,
        now=now,
        description=_period_description(plan),
        quantity=subscription.quantity,
        unit_amount_minor=subscription.unit_amount_minor,
    )


def issue_proration_invoice(
    session: Session,
    subscription: Subscription,
    *,
    charge_subtotal_minor: int,
    period_start: datetime,
    period_end: datetime,
    now: datetime,
    description: str,
) -> Invoice:
    """Invoice the positive prorated difference of a mid-period change.

    The unused remainder of the old plan is embedded in the charge (the
    caller passes ``new_remainder - old_remainder``), so the invoice has
    one honest line item and no negative amounts.
    """
    amounts = compute_amounts(session, subscription, subtotal_minor=charge_subtotal_minor)
    return write_invoice(
        session,
        subscription,
        amounts=amounts,
        period_start=period_start,
        period_end=period_end,
        now=now,
        description=description,
        quantity=1,
        unit_amount_minor=charge_subtotal_minor,
    )


def _advance_period(
    subscription: Subscription, *, start: datetime, plan: Plan
) -> None:
    subscription.current_period_start = start
    subscription.current_period_end = add_interval(
        start, plan.interval_unit, plan.interval_count
    )


def run_billing_cycle(session: Session, *, now: datetime | None = None) -> dict[str, object]:
    """Run all billing duties; returns stats for logging/ops."""
    stats = BillingRunStats()
    now = now or datetime.now(UTC)
    catalog = CatalogRepository(session)

    # Row locks (Phase 48): SKIP LOCKED makes concurrent cycles safe. The
    # worker and a manual admin run can overlap; without the lock both
    # would read the same due period and issue two invoices for it.
    # Exactly one cycle claims a subscription; the other skips it and
    # picks it up next tick if it is still due.

    # 1) Trial end -> active + first invoice.
    trials = session.scalars(
        select(Subscription)
        .where(
            Subscription.status == SubscriptionStatus.trialing,
            Subscription.trial_ends_at.isnot(None),
            Subscription.trial_ends_at <= now,
        )
        .with_for_update(skip_locked=True)
    ).all()
    for subscription in trials:
        trial_end = subscription.trial_ends_at
        assert trial_end is not None
        assert_subscription_transition(subscription.status, SubscriptionStatus.active)
        subscription.status = SubscriptionStatus.active
        plan = catalog.get_plan(subscription.plan_id)
        if plan is None:
            continue
        _advance_period(subscription, start=trial_end, plan=plan)
        new_end = subscription.current_period_end
        assert new_end is not None
        invoice = issue_invoice(
            session,
            subscription,
            period_start=trial_end,
            period_end=new_end,
            now=now,
        )
        stats.trials_activated += 1
        stats.first_invoices += 1
        stats.numbers.append(invoice.number)

    # 2) Renewals for active subscriptions whose period has ended.
    due_renewals = session.scalars(
        select(Subscription)
        .where(
            Subscription.status == SubscriptionStatus.active,
            Subscription.current_period_end.isnot(None),
            Subscription.current_period_end <= now,
        )
        .with_for_update(skip_locked=True)
    ).all()
    for subscription in due_renewals:
        previous_end = subscription.current_period_end
        assert previous_end is not None
        plan = catalog.get_plan(subscription.plan_id)
        if plan is None:
            continue
        _advance_period(subscription, start=previous_end, plan=plan)
        new_end = subscription.current_period_end
        assert new_end is not None
        invoice = issue_invoice(
            session,
            subscription,
            period_start=previous_end,
            period_end=new_end,
            now=now,
        )
        stats.renewal_invoices += 1
        stats.numbers.append(invoice.number)

    # 3) Past-due: open invoices past their due date on billable subscriptions.
    overdue = session.scalars(
        select(Invoice)
        .where(
            Invoice.status == InvoiceStatus.open,
            Invoice.due_date < now,
        )
        .with_for_update(skip_locked=True)
    ).all()
    for db_invoice in overdue:
        overdue_subscription = session.get(Subscription, db_invoice.subscription_id)
        if overdue_subscription is None or overdue_subscription.status != SubscriptionStatus.active:
            continue  # past_due stays past_due; ended subscriptions are untouched
        assert_subscription_transition(overdue_subscription.status, SubscriptionStatus.past_due)
        overdue_subscription.status = SubscriptionStatus.past_due
        stats.past_due_marked += 1

    logger.info(
        "billing_cycle_completed",
        **stats.as_dict(),
        ran_at=now.isoformat(),
    )
    return stats.as_dict()


class InvoiceService:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_invoice(self, invoice_id: uuid.UUID, *, actor) -> Invoice:
        invoice = self._session.get(Invoice, invoice_id)
        if invoice is None:
            raise NotFoundError("Invoice not found.")
        if actor.role == UserRole.customer and invoice.customer_id != actor.id:
            raise PermissionDeniedError("This invoice belongs to another customer.")
        return invoice

    def list_invoices(self, *, actor, customer_id: uuid.UUID | None,
                      subscription_id: uuid.UUID | None, status: InvoiceStatus | None,
                      limit: int, offset: int) -> list[Invoice]:
        stmt = select(Invoice).order_by(Invoice.issued_at.desc())
        if actor.role == UserRole.customer:
            customer_id = actor.id
        if customer_id is not None:
            stmt = stmt.where(Invoice.customer_id == customer_id)
        if subscription_id is not None:
            stmt = stmt.where(Invoice.subscription_id == subscription_id)
        if status is not None:
            stmt = stmt.where(Invoice.status == status)
        return list(self._session.scalars(stmt.limit(limit).offset(offset)))

    def void(self, invoice_id: uuid.UUID) -> Invoice:
        invoice = self._session.get(Invoice, invoice_id)
        if invoice is None:
            raise NotFoundError("Invoice not found.")
        if invoice.status != InvoiceStatus.open:
            raise ConflictError(
                f"Only open invoices can be voided (invoice is {invoice.status.value})."
            )
        if invoice.amount_paid_minor != 0:
            raise ConflictError("Invoices with recorded payments cannot be voided.")
        invoice.status = InvoiceStatus.void
        invoice.voided_at = datetime.now(UTC)
        # Voiding the invoice that caused past_due must clear the flag once
        # no other overdue invoice remains; otherwise a waived charge would
        # leave the subscription permanently past_due with nothing to pay
        # (Phase 49, found by the consistency review).
        subscription = self._session.get(Subscription, invoice.subscription_id)
        if (
            subscription is not None
            and subscription.status == SubscriptionStatus.past_due
            and not has_other_overdue_invoice(
                self._session,
                subscription_id=subscription.id,
                exclude_invoice_id=invoice.id,
            )
        ):
            assert_subscription_transition(
                subscription.status, SubscriptionStatus.active
            )
            subscription.status = SubscriptionStatus.active
        return invoice
