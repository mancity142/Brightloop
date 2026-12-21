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
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import structlog
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError, PermissionDeniedError
from app.core.money import round_half_up
from app.core.pagination import keyset_condition
from app.core.periods import add_interval
from app.core.state_machine import assert_subscription_transition
from app.models.catalog import Plan
from app.models.discounts import Discount
from app.models.invoices import Invoice, InvoiceLineItem, InvoiceStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import UserRole
from app.repositories.catalog_repository import CatalogRepository
from app.services.discount_service import compute_discount_minor
from app.services.document_numbers import next_document_number
from app.services.invoice_documents import attach_invoice_document, send_invoice_email
from app.services.webhooks import emit_event

logger = structlog.get_logger(__name__)

INVOICE_PREFIX = "INV"
# Advisory-lock key for "one billing cycle at a time" (Phase 56).
CYCLE_LOCK_KEY = "brightloop:billing_cycle"


@dataclass
class BillingRunStats:
    trials_activated: int = 0
    renewal_invoices: int = 0
    first_invoices: int = 0
    past_due_marked: int = 0
    scheduled_cancellations: int = 0
    auto_closed: int = 0
    usage_invoices: int = 0
    usage_charges: int = 0
    skipped_locked: int = 0
    numbers: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "trials_activated": self.trials_activated,
            "renewal_invoices": self.renewal_invoices,
            "first_invoices": self.first_invoices,
            "past_due_marked": self.past_due_marked,
            "scheduled_cancellations": self.scheduled_cancellations,
            "auto_closed": self.auto_closed,
            "usage_invoices": self.usage_invoices,
            "usage_charges": self.usage_charges,
            "skipped_locked": self.skipped_locked,
            "invoices": list(self.numbers),
        }


def next_invoice_number(session: Session) -> str:
    """Sequential document number, guarded by a row lock on the counter."""
    return next_document_number(
        session, name="invoice", prefix=INVOICE_PREFIX, width=6
    )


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
    now = now or utcnow()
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


@dataclass(frozen=True)
class InvoiceLineSpec:
    """One invoice line, used for multi-line metered invoices."""

    description: str
    quantity: int
    unit_amount_minor: int
    amount_minor: int
    metric_key: str | None = None
    variant_label: str | None = None
    variant_price_adjustment_minor: int = 0
    seats_per_unit: int = 0
    seats_total: int = 0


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


def invoice_event_data(invoice: Invoice) -> dict[str, object]:
    """The public, customer-safe shape of an invoice for webhook receivers."""
    return {
        "invoice_id": str(invoice.id),
        "number": invoice.number,
        "subscription_id": str(invoice.subscription_id),
        "customer_id": str(invoice.customer_id),
        "currency": invoice.currency,
        "status": invoice.status.value,
        "period_start": invoice.period_start.isoformat(),
        "period_end": invoice.period_end.isoformat(),
        "subtotal_minor": invoice.subtotal_minor,
        "discount_minor": invoice.discount_minor,
        "tax_minor": invoice.tax_minor,
        "total_minor": invoice.total_minor,
        "amount_paid_minor": invoice.amount_paid_minor,
        "issued_at": invoice.issued_at.isoformat(),
        "due_date": invoice.due_date.isoformat(),
    }


def emit_subscription_status(
    session: Session,
    subscription: Subscription,
    *,
    previous: SubscriptionStatus,
) -> None:
    """Record a webhook for a status change that is already being made."""
    emit_event(
        session,
        customer_id=subscription.customer_id,
        event_type="subscription.status_changed",
        data={
            "subscription_id": str(subscription.id),
            "from_status": previous.value,
            "to_status": subscription.status.value,
            "plan_id": str(subscription.plan_id),
        },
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
    kind: str = "subscription",
    lines: Sequence[InvoiceLineSpec] | None = None,
) -> Invoice:
    """Persist an invoice plus its line items.

    ``lines`` is for metered invoices that carry one line per metric; the
    single-line arguments are the fixed/proration path. ``amounts.subtotal``
    must equal the sum of the lines - the caller computes it from them.

    A zero-total invoice is settled at issuance (Phase 76): it is written
    ``paid`` with ``amount_paid_minor == total_minor == 0`` and ``paid_at``
    set. Otherwise a fully discounted invoice would sit ``open`` and the
    dunning ladder would chase a customer who owes nothing.
    """
    settled = amounts.total_minor == 0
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
        status=InvoiceStatus.paid if settled else InvoiceStatus.open,
        kind=kind,
        issued_at=now,
        due_date=now
        + timedelta(
            days=(
                subscription.payment_terms_days
                if subscription.payment_terms_days is not None
                else get_settings().invoice_due_days
            )
        ),
        paid_at=now if settled else None,
    )
    session.add(invoice)
    session.flush()
    resolved = lines or [
        InvoiceLineSpec(
            description=description,
            quantity=quantity,
            unit_amount_minor=unit_amount_minor,
            amount_minor=amounts.subtotal_minor,
        )
    ]
    for line in resolved:
        session.add(
            InvoiceLineItem(
                invoice_id=invoice.id,
                description=line.description,
                quantity=line.quantity,
                unit_amount_minor=line.unit_amount_minor,
                amount_minor=line.amount_minor,
                metric_key=line.metric_key,
                variant_label=line.variant_label,
                variant_price_adjustment_minor=line.variant_price_adjustment_minor,
                seats_per_unit=line.seats_per_unit,
                seats_total=line.seats_total,
            )
        )
    session.flush()
    attach_invoice_document(session, invoice, subscription)
    emit_event(
        session,
        customer_id=invoice.customer_id,
        event_type="invoice.created",
        data=invoice_event_data(invoice),
        occurred_at=now,
    )
    if settled:
        # There is no payment to announce, but the document is already paid.
        emit_event(
            session,
            customer_id=invoice.customer_id,
            event_type="invoice.paid",
            data=invoice_event_data(invoice),
            occurred_at=now,
        )
    elif kind == "subscription":
        # Sprint 3 auto-collection: if the customer has a saved default method,
        # charge the renewal immediately. A gateway outage must never roll back
        # the issued invoice - the dunning ladder is the fallback.
        from app.services.payment_service import PaymentService

        try:
            PaymentService(session).auto_charge_invoice(invoice.id)
        except Exception:
            logger.exception(
                "invoice_auto_charge_failed_on_issue",
                invoice_number=invoice.number,
            )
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
        description=_period_description(plan)
        + (
            f" [{subscription.variant_label}]"
            if subscription.variant_label
            else ""
        ),
        quantity=subscription.quantity,
        unit_amount_minor=subscription.unit_amount_minor,
        lines=[
            InvoiceLineSpec(
                description=_period_description(plan)
                + (
                    f" [{subscription.variant_label}]"
                    if subscription.variant_label
                    else ""
                ),
                quantity=subscription.quantity,
                unit_amount_minor=subscription.unit_amount_minor,
                amount_minor=subtotal_minor,
                variant_label=subscription.variant_label,
                variant_price_adjustment_minor=(
                    subscription.variant_price_adjustment_minor
                ),
                seats_per_unit=subscription.seats_per_unit,
                seats_total=subscription.seats_total,
            )
        ],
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
        kind="proration",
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
    now = now or utcnow()
    catalog = CatalogRepository(session)
    # Local import: usage billing needs ``write_invoice`` from this module, so
    # a module-level import would be circular.
    from app.services.usage_billing import bill_open_usage

    # One cycle at a time (Phase 56). The worker tick and an admin-triggered
    # run can otherwise overlap; the advisory transaction lock makes the
    # second run a fast no-op instead of a pile-up of row locks. It is
    # released automatically when this transaction commits or rolls back.
    lock_acquired = session.scalar(
        select(func.pg_try_advisory_xact_lock(func.hashtextextended(CYCLE_LOCK_KEY, 0)))
    )
    if not lock_acquired:
        stats.skipped_locked = 1
        logger.info("billing_cycle_skipped_lock_held", ran_at=now.isoformat())
        return stats.as_dict()

    # 0) Scheduled cancellations (Phase 56). Honour the promise: service
    # continues to the end of the trial/paid period, then the subscription
    # ends with NO renewal invoice. Running before trials/renewals means the
    # later queries never see these rows.
    scheduled = session.scalars(
        select(Subscription)
        .where(
            Subscription.cancel_at_period_end.is_(True),
            Subscription.status.in_(
                (
                    SubscriptionStatus.trialing,
                    SubscriptionStatus.active,
                    SubscriptionStatus.past_due,
                    SubscriptionStatus.paused,
                )
            ),
            or_(
                and_(
                    Subscription.status == SubscriptionStatus.trialing,
                    Subscription.trial_ends_at.isnot(None),
                    Subscription.trial_ends_at <= now,
                ),
                and_(
                    Subscription.status != SubscriptionStatus.trialing,
                    Subscription.current_period_end.isnot(None),
                    Subscription.current_period_end <= now,
                ),
            ),
        )
        .with_for_update(skip_locked=True)
    ).all()
    for subscription in scheduled:
        # Metered usage for the final period is billed in arrears even though
        # no renewal invoice is issued (Phase 68). The cursor keeps the
        # segment exact after a mid-period plan change (Phase 73).
        if subscription.status == SubscriptionStatus.trialing:
            # Trial usage is free (Phase 76). A scheduled cancellation during
            # the trial ends at the trial boundary; billing to
            # ``current_period_end`` would charge usage that the trial promised
            # to include. Advance the cursor so nothing stays open.
            subscription.usage_period_start = subscription.trial_ends_at or now
        else:
            usage_period_end = subscription.current_period_end
            if usage_period_end is not None:
                usage = bill_open_usage(
                    session,
                    subscription,
                    until=usage_period_end,
                    now=now,
                )
                if usage.invoice is not None:
                    stats.usage_invoices += 1
                    stats.numbers.append(usage.invoice.number)
                stats.usage_charges += usage.charges
        previous_status = subscription.status
        assert_subscription_transition(
            subscription.status, SubscriptionStatus.canceled
        )
        subscription.status = SubscriptionStatus.canceled
        subscription.canceled_at = now
        emit_subscription_status(
            session, subscription, previous=previous_status
        )
        stats.scheduled_cancellations += 1

    # Sessions run with ``autoflush=False``, so make the cancellations visible
    # to the trial/renewal SELECTs below before they run. Without this the
    # same rows would still look due and get renewed.
    session.flush()

    # 0b) Hard service end (Sprint 2). A subscription whose ``ends_at`` has
    # passed is expired instead of renewed: the final metre of metered usage
    # is billed in arrears, then no renewal invoice is issued. Running before
    # the renewal query means these rows can never be picked up for renewal.
    ended = session.scalars(
        select(Subscription)
        .where(
            Subscription.ends_at.isnot(None),
            Subscription.ends_at <= now,
            Subscription.status.in_(
                (
                    SubscriptionStatus.trialing,
                    SubscriptionStatus.active,
                    SubscriptionStatus.past_due,
                    SubscriptionStatus.paused,
                )
            ),
        )
        .with_for_update(skip_locked=True)
    ).all()
    for subscription in ended:
        end = subscription.ends_at
        assert end is not None
        if subscription.status == SubscriptionStatus.trialing:
            # Trial usage is free; just close the cursor at the hard end.
            subscription.usage_period_start = end
        else:
            usage = bill_open_usage(
                session,
                subscription,
                until=end,
                now=now,
            )
            if usage.invoice is not None:
                stats.usage_invoices += 1
                stats.numbers.append(usage.invoice.number)
            stats.usage_charges += usage.charges
        previous_status = subscription.status
        assert_subscription_transition(
            subscription.status, SubscriptionStatus.expired
        )
        subscription.status = SubscriptionStatus.expired
        subscription.cancel_at_period_end = False
        emit_subscription_status(
            session, subscription, previous=previous_status
        )
        stats.auto_closed += 1

    session.flush()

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
        previous_status = subscription.status
        assert_subscription_transition(subscription.status, SubscriptionStatus.active)
        subscription.status = SubscriptionStatus.active
        emit_subscription_status(
            session, subscription, previous=previous_status
        )
        plan = catalog.get_plan(subscription.plan_id)
        if plan is None:
            continue
        _advance_period(subscription, start=trial_end, plan=plan)
        # A trial includes metered usage: skip it rather than bill the trial
        # window under the newly active subscription (Phase 73).
        subscription.usage_period_start = trial_end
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
        if subscription.usage_period_start is None:
            subscription.usage_period_start = subscription.current_period_start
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
        # Bill the usage of the segment that just closed, in arrears, under
        # the plan that governed it (Phases 68 and 73).
        usage = bill_open_usage(
            session,
            subscription,
            until=previous_end,
            now=now,
        )
        if usage.invoice is not None:
            stats.usage_invoices += 1
            stats.numbers.append(usage.invoice.number)
        stats.usage_charges += usage.charges

    # 2b) Paused subscriptions whose paid period has elapsed. A subscription
    # paused forever used to leave its final usage window open and unbilled.
    # Closing it advances the cursor to the old period end, so the next tick
    # is a no-op and a later resume cannot bill the same window twice.
    paused_elapsed = session.scalars(
        select(Subscription)
        .where(
            Subscription.status == SubscriptionStatus.paused,
            Subscription.current_period_end.isnot(None),
            Subscription.current_period_end <= now,
        )
        .with_for_update(skip_locked=True)
    ).all()
    for subscription in paused_elapsed:
        period_end = subscription.current_period_end
        assert period_end is not None
        if subscription.usage_period_start is None:
            subscription.usage_period_start = subscription.current_period_start
        usage = bill_open_usage(
            session,
            subscription,
            until=period_end,
            now=now,
        )
        if usage.invoice is not None:
            stats.usage_invoices += 1
            stats.numbers.append(usage.invoice.number)
        stats.usage_charges += usage.charges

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
        # Lock the subscription before deciding its status (Phase 58). The
        # invoice lock alone does not serialize with cancel/pause, so a
        # cancel that commits first could otherwise be overwritten back to
        # past_due. SKIP LOCKED leaves a busy subscription for the next tick.
        overdue_subscription = session.scalar(
            select(Subscription)
            .where(Subscription.id == db_invoice.subscription_id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if overdue_subscription is None or overdue_subscription.status != SubscriptionStatus.active:
            continue  # past_due stays past_due; ended subscriptions are untouched
        previous_status = overdue_subscription.status
        assert_subscription_transition(overdue_subscription.status, SubscriptionStatus.past_due)
        overdue_subscription.status = SubscriptionStatus.past_due
        emit_subscription_status(
            session, overdue_subscription, previous=previous_status
        )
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
                      limit: int, offset: int,
                      start_date: datetime | None = None,
                      end_date: datetime | None = None,
                      cursor: str | None = None) -> list[Invoice]:
        stmt = select(Invoice).order_by(
            Invoice.issued_at.desc(), Invoice.id.desc()
        )
        if actor.role == UserRole.customer:
            customer_id = actor.id
        if customer_id is not None:
            stmt = stmt.where(Invoice.customer_id == customer_id)
        if subscription_id is not None:
            stmt = stmt.where(Invoice.subscription_id == subscription_id)
        if status is not None:
            stmt = stmt.where(Invoice.status == status)
        if start_date is not None:
            stmt = stmt.where(Invoice.issued_at >= start_date)
        if end_date is not None:
            stmt = stmt.where(Invoice.issued_at <= end_date)
        condition = keyset_condition(
            Invoice, Invoice.issued_at, cursor
        )
        if condition is not None:
            stmt = stmt.where(condition)
        return list(self._session.scalars(stmt.limit(limit).offset(offset)))

    def send(self, invoice_id: uuid.UUID, *, actor) -> Invoice:
        """Queue the invoice email again from its immutable snapshot."""
        if actor.role == UserRole.customer:
            raise PermissionDeniedError("Only staff can send invoices.")
        invoice = self.get_invoice(invoice_id, actor=actor)
        if invoice.status == InvoiceStatus.void:
            raise ConflictError("Void invoices cannot be sent.")
        return send_invoice_email(self._session, invoice)

    def void(self, invoice_id: uuid.UUID) -> Invoice:
        # Row lock: a concurrent payment may be crediting this invoice right
        # now. Without the lock this method could read ``open``/``amount_paid
        # == 0``, then commit ``void`` after the payment commits, leaving a
        # void invoice with money recorded against it (an invariant breach).
        # Payment paths lock the same row (Phase 48/56), so this serializes
        # with them and the checks below see the post-payment state.
        invoice = self._session.scalar(
            select(Invoice).where(Invoice.id == invoice_id).with_for_update()
        )
        if invoice is None:
            raise NotFoundError("Invoice not found.")
        if invoice.status != InvoiceStatus.open:
            raise ConflictError(
                f"Only open invoices can be voided (invoice is {invoice.status.value})."
            )
        if invoice.amount_paid_minor != 0:
            raise ConflictError("Invoices with recorded payments cannot be voided.")
        invoice.status = InvoiceStatus.void
        invoice.voided_at = utcnow()
        emit_event(
            self._session,
            customer_id=invoice.customer_id,
            event_type="invoice.voided",
            data=invoice_event_data(invoice),
        )
        # Voiding the invoice that caused past_due must clear the flag once
        # no other overdue invoice remains; otherwise a waived charge would
        # leave the subscription permanently past_due with nothing to pay
        # (Phase 49, found by the consistency review).
        subscription = self._session.scalar(
            select(Subscription)
            .where(Subscription.id == invoice.subscription_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            subscription is not None
            and subscription.status == SubscriptionStatus.past_due
            and not has_other_overdue_invoice(
                self._session,
                subscription_id=subscription.id,
                exclude_invoice_id=invoice.id,
            )
        ):
            previous_status = subscription.status
            assert_subscription_transition(
                subscription.status, SubscriptionStatus.active
            )
            subscription.status = SubscriptionStatus.active
            emit_subscription_status(
                self._session, subscription, previous=previous_status
            )
        return invoice
