"""Dunning ladder: automated collection steps for overdue open invoices.

Schedule (``DUNNING_SCHEDULE_DAYS``, default ``0,3,7,10``), measured in days
past the invoice due date. Step kinds by position:

- every step except the last two: ``reminder``
- second-to-last step: ``final_notice``
- last step: ``suspend`` - the subscription is expired (state machine:
  ``past_due -> expired``) and a suspension notice is sent.

Rules:
- Only open invoices on ``active``/``past_due`` subscriptions are collected;
  paid or void invoices drop out of the ladder automatically, and a payment
  that lands mid-ladder stops it (the subscription returns to ``active``).
- One attempt per step per invoice (keyed by attempt number, enforced by a
  DB unique constraint) - a re-run is a no-op for steps already taken.
- The notice is written to the email outbox in the same transaction as the
  attempt (Phase 47), so a recorded step always has a deliverable email
  (``email_queued=true``); the outbox owns delivery and retries. This
  replaced the old "send now, record the failure" behaviour, which lost
  the message on an SMTP outage.
- Randomized holdout (Sprint 4): ``DUNNING_HOLDOUT_PERCENT`` (default 10,
  ``0`` disables, tests run with 0) assigns a deterministic share of overdue
  invoices to a no-dunning control arm - no retry, reminder, final notice or
  suspension. The arm (``invoices.dunning_holdout``) is persisted the first
  time the ladder sees the invoice, so changing the percentage later never
  re-shuffles history. The recovery report compares both arms to measure
  causal lift; the arm only exists for measurement, never for billing.

See DECISIONS-039 (ladder) and DECISIONS-054 (outbox).
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from itertools import pairwise
from typing import Any

import structlog
from sqlalchemy import func, select

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.errors import GatewayError, ValidationError
from app.core.metrics import increment_counter
from app.core.state_machine import assert_subscription_transition
from app.models.dunning import DunningAttempt, DunningKind
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User
from app.services.billing_engine import emit_subscription_status
from app.services.declines import RetryPolicy, policy_for
from app.services.invoice_pdf import format_minor
from app.services.outbox import enqueue_email
from app.services.payment_service import PaymentService

logger = structlog.get_logger(__name__)

# Advisory-lock key for "one dunning run at a time" (Phase 58). The worker
# tick and POST /admin/dunning/run can overlap; without this guard both could
# pass the "attempt already exists" check and race into the unique constraint,
# aborting the whole worker transaction (billing included).
DUNNING_LOCK_KEY = "brightloop:dunning_ladder"

STEP_KIND_BY_OFFSET_FROM_END = {-1: DunningKind.suspend, -2: DunningKind.final_notice}


def holdout_bucket(invoice_id: uuid.UUID) -> int:
    """Deterministic 0-99 bucket for the dunning holdout.

    Hashing the invoice id (not the customer) gives a stable, reproducible
    split that needs no assignment table: the ladder and the recovery report
    compute the same arm for the same invoice. It is pseudo-random with
    respect to customer behaviour, which is what makes the control arm usable.
    """
    digest = hashlib.sha256(f"dunning-holdout:{invoice_id}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 100


def is_holdout(invoice_id: uuid.UUID, percent: int) -> bool:
    """Whether an invoice is in the no-dunning control arm."""
    return percent > 0 and holdout_bucket(invoice_id) < percent


def parse_schedule(raw: str) -> list[int]:
    """Parse ``DUNNING_SCHEDULE_DAYS`` into strictly increasing day offsets."""
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    days: list[int] = []
    for part in parts:
        try:
            value = int(part)
        except ValueError as exc:
            raise ValidationError(
                f"DUNNING_SCHEDULE_DAYS contains a non-integer: {part!r}.",
                details={"field": "DUNNING_SCHEDULE_DAYS"},
            ) from exc
        days.append(value)
    if not days:
        raise ValidationError(
            "DUNNING_SCHEDULE_DAYS is empty.",
            details={"field": "DUNNING_SCHEDULE_DAYS"},
        )
    if any(b <= a for a, b in pairwise(days)):
        raise ValidationError(
            "DUNNING_SCHEDULE_DAYS must be strictly increasing "
            f"(got {raw!r}).",
            details={"field": "DUNNING_SCHEDULE_DAYS"},
        )
    return days


def _kind_for_step(index: int, total: int) -> DunningKind:
    offset_from_end = index - total
    kind = STEP_KIND_BY_OFFSET_FROM_END.get(offset_from_end)
    return kind if kind is not None else DunningKind.reminder


def _email_body(
    *,
    kind: DunningKind,
    invoice: Invoice,
    days_overdue: int,
    policy: RetryPolicy | None = None,
) -> str:
    # Integer minor units, formatted without ever using a float.
    amount = format_minor(invoice.total_minor, invoice.currency)
    common = (
        f"Invoice {invoice.number} for {amount} has been unpaid for "
        f"{days_overdue} day(s) past its due date."
    )
    # A suspension notice is about access ending; mixing in "retry your card"
    # would promise a resumption the state machine does not perform. Earlier
    # steps carry the class-specific next action instead.
    guidance = (
        f"\n\n{policy.customer_guidance}"
        if policy is not None and kind != DunningKind.suspend
        else ""
    )
    if kind == DunningKind.reminder:
        return (
            f"Hello,\n\n{common}\n\nThis is a payment reminder. If you have "
            "already paid, please ignore this email; your access continues "
            f"unchanged.{guidance}\n\n- Brightloop Billing\n"
        )
    if kind == DunningKind.final_notice:
        return (
            f"Hello,\n\n{common}\n\nThis is a final notice: without payment, "
            f"the subscription will be suspended and access will end.{guidance}"
            "\n\n- Brightloop Billing\n"
        )
    return (
        f"Hello,\n\n{common}\n\nThe subscription has now been suspended and "
        "service access has ended. Paying the invoice settles the balance; it "
        "does not restart this subscription. Start a new subscription or "
        "contact support to resume service.\n\n- Brightloop Billing\n"
    )


_SUBJECTS = {
    DunningKind.reminder: "Payment reminder",
    DunningKind.final_notice: "Final notice before suspension",
    DunningKind.suspend: "Subscription suspended - action needed",
}


def _latest_decline_policies(
    session: Any, invoice_ids: list[uuid.UUID]
) -> dict[uuid.UUID, RetryPolicy]:
    """One query for the newest decline reason per invoice.

    Set-based on purpose: the ladder may hold thousands of invoices and a
    per-invoice lookup would add a query each. Only payments that recorded a
    reason qualify; an expired link is not a card decline.
    """
    if not invoice_ids:
        return {}
    rows = session.scalars(
        select(Payment)
        .where(
            Payment.invoice_id.in_(invoice_ids),
            Payment.decline_code.is_not(None),
        )
        .order_by(Payment.invoice_id, Payment.created_at.desc())
    ).all()
    policies: dict[uuid.UUID, RetryPolicy] = {}
    for payment in rows:
        if payment.invoice_id in policies:
            continue
        policy = policy_for(payment.decline_code, payment.decline_message)
        if policy is not None:
            policies[payment.invoice_id] = policy
    return policies


def run_dunning_ladder(
    session: Any,
    *,
    now: datetime | None = None,
) -> dict[str, object]:
    """Advance the ladder for every overdue open invoice; returns stats."""
    now = now or utcnow()
    settings = get_settings()
    schedule = parse_schedule(settings.dunning_schedule_days)
    holdout_percent = settings.dunning_holdout_percent
    stats: dict[str, int] = {"reminders_sent": 0, "final_notices": 0,
                             "suspensions": 0, "emails_queued": 0,
                             "usage_invoices": 0, "usage_charges": 0,
                             "auto_charged": 0, "auto_declined": 0,
                             "skipped_locked": 0, "holdout_skipped": 0}

    # One dunning run at a time (Phase 58). A second concurrent run returns
    # immediately instead of racing the first into the per-step unique
    # constraint (which would abort the caller's whole transaction).
    lock_acquired = session.scalar(
        select(
            func.pg_try_advisory_xact_lock(
                func.hashtextextended(DUNNING_LOCK_KEY, 0)
            )
        )
    )
    if not lock_acquired:
        stats["skipped_locked"] = 1
        logger.info("dunning_ladder_skipped_lock_held", ran_at=now.isoformat())
        return dict(stats)

    # Row locks (Phase 58): SKIP LOCKED keeps a payment that is crediting an
    # invoice from blocking the ladder. A skipped invoice is picked up on the
    # next tick, by which time the payment has committed and the invoice may
    # no longer be open.
    invoices = session.scalars(
        select(Invoice)
        .where(Invoice.status == InvoiceStatus.open)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).all()
    # Set-based eager loading (Sprint 3). The ladder used to issue one query
    # per step for the attempt and one per invoice for the subscription and
    # customer; on a large backlog that was the dominant cost. One query per
    # association now feeds the loop from dictionaries.
    invoice_ids = [invoice.id for invoice in invoices]
    subscriptions: dict[uuid.UUID, Subscription] = {}
    customers: dict[uuid.UUID, User] = {}
    existing_steps: dict[uuid.UUID, set[int]] = {}
    if invoice_ids:
        subscriptions = {
            subscription.id: subscription
            for subscription in session.scalars(
                select(Subscription)
                .where(
                    Subscription.id.in_(
                        {invoice.subscription_id for invoice in invoices}
                    )
                )
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
        }
        customers = {
            user.id: user
            for user in session.scalars(
                select(User).where(
                    User.id.in_({invoice.customer_id for invoice in invoices})
                )
            )
        }
        for attempt in session.scalars(
            select(DunningAttempt).where(
                DunningAttempt.invoice_id.in_(invoice_ids)
            )
        ):
            existing_steps.setdefault(attempt.invoice_id, set()).add(
                attempt.attempt_number
            )
    decline_policies = _latest_decline_policies(session, invoice_ids)
    for invoice in invoices:
        if invoice.due_date is None:
            continue
        days_overdue = (now - invoice.due_date).days
        if days_overdue < 0:
            continue
        # The subscription was locked in the bulk load above. A subscription
        # held by another transaction is absent (SKIP LOCKED) and is retried
        # next tick rather than blocking the run.
        subscription = subscriptions.get(invoice.subscription_id)
        if subscription is None or subscription.status not in (
            SubscriptionStatus.active,
            SubscriptionStatus.past_due,
        ):
            continue
        # Randomized control arm (Sprint 4): holdout invoices get no retry,
        # no reminder, no final notice and no suspension. They stay open and
        # the customer can still pay through the normal flow. The recovery
        # report compares this arm with treated invoices to measure lift.
        # The arm is persisted on first encounter so changing the holdout
        # percentage later never re-shuffles historical assignment.
        holdout = invoice.dunning_holdout
        if holdout is None:
            holdout = is_holdout(invoice.id, holdout_percent)
            invoice.dunning_holdout = holdout
        if holdout:
            stats["holdout_skipped"] += 1
            continue

        for index, offset_days in enumerate(schedule):
            if days_overdue < offset_days:
                break  # schedule is strictly increasing
            kind = _kind_for_step(index, len(schedule))
            if (index + 1) in existing_steps.get(invoice.id, set()):
                continue  # step already taken; DB constraint backs this up

            # Active retry before any notice (Sprint 3). A hard decline stops
            # further card retries for this invoice; soft declines are retried
            # on the next step. The attempt number is offset past the initial
            # issuance auto-charge so the gateway idempotency keys never clash.
            policy = decline_policies.get(invoice.id)
            if policy is None or policy.retryable:
                try:
                    charged = PaymentService(session).auto_charge_invoice(
                        invoice.id, attempt=index + 2
                    )
                except (GatewayError, ValidationError):
                    logger.exception(
                        "dunning_auto_charge_failed",
                        invoice_number=invoice.number,
                    )
                    charged = None
                if charged is not None and charged.status == PaymentStatus.succeeded:
                    stats["auto_charged"] += 1
                    break  # invoice settled: no email, no further steps
                if charged is not None and charged.status == PaymentStatus.failed:
                    stats["auto_declined"] += 1
                    policy = policy_for(
                        charged.decline_code, charged.decline_message
                    )
                    if policy is not None:
                        decline_policies[invoice.id] = policy

            email_queued = False
            customer = customers.get(invoice.customer_id)
            customer_email = customer.email if customer is not None else None
            if customer_email:
                # Same transaction as the attempt row: the email exists iff
                # the recorded step does. Delivery/retries are the outbox's
                # job (Phase 47).
                enqueue_email(
                    session,
                    to=str(customer_email),
                    subject=f"{_SUBJECTS[kind]}: invoice {invoice.number}",
                    body=_email_body(
                        kind=kind,
                        invoice=invoice,
                        days_overdue=days_overdue,
                        policy=policy,
                    ),
                )
                email_queued = True
                stats["emails_queued"] += 1
                if policy is not None and kind != DunningKind.suspend:
                    increment_counter(
                        "bl_dunning_decline_notices_total",
                        doc="Dunning notices that carried decline-specific "
                        "guidance, by decline class and step.",
                        decline_class=policy.decline_class.value,
                        kind=kind.value,
                    )

            increment_counter(
                "bl_dunning_total",
                kind=kind.value,
                result="email_queued" if email_queued else "no_email",
            )

            session.add(
                DunningAttempt(
                    invoice_id=invoice.id,
                    customer_id=invoice.customer_id,
                    attempt_number=index + 1,
                    kind=kind,
                    email_queued=email_queued,
                )
            )
            if kind == DunningKind.reminder:
                stats["reminders_sent"] += 1
            elif kind == DunningKind.final_notice:
                stats["final_notices"] += 1
            else:  # suspend
                # Bill the open metered segment BEFORE the subscription is
                # expired (Phase 76). Suspension closes service; usage already
                # consumed must still be invoiced, and doing it after the
                # status transition would leave no later billing cycle to
                # pick it up (only active/past_due periods are renewed).
                from app.services.usage_billing import bill_open_usage

                usage = bill_open_usage(
                    session, subscription, until=now, now=now
                )
                if usage.invoice is not None:
                    stats["usage_invoices"] += 1
                stats["usage_charges"] += usage.charges
                previous_status = subscription.status
                assert_subscription_transition(
                    subscription.status, SubscriptionStatus.expired
                )
                subscription.status = SubscriptionStatus.expired
                emit_subscription_status(
                    session, subscription, previous=previous_status
                )
                stats["suspensions"] += 1
                logger.warning(
                    "dunning_subscription_suspended",
                    invoice_number=invoice.number,
                    subscription_id=str(subscription.id),
                    days_overdue=days_overdue,
                )

    logger.info("dunning_ladder_completed", **stats, ran_at=now.isoformat())
    return dict(stats)
