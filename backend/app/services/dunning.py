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
- The attempt is recorded even when email delivery fails (flagged
  ``email_sent=false``): re-sending on every worker tick would spam the
  customer during an SMTP outage, and delivery failures are already
  alerted via ``bl_email_send_total`` (Phase 26).

See DECISIONS-039 for the trade-off discussion.
"""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

import structlog
from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import ValidationError
from app.core.metrics import increment_counter
from app.core.state_machine import assert_subscription_transition
from app.models.dunning import DunningAttempt, DunningKind
from app.models.invoices import Invoice, InvoiceStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User
from app.services.email import EmailSender, InMemoryEmailSender

logger = structlog.get_logger(__name__)

STEP_KIND_BY_OFFSET_FROM_END = {-1: DunningKind.suspend, -2: DunningKind.final_notice}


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


def _email_body(*, kind: DunningKind, invoice: Invoice, days_overdue: int) -> str:
    amount = f"{invoice.total_minor / 100:.2f} {invoice.currency}"
    common = (
        f"Invoice {invoice.number} for {amount} has been unpaid for "
        f"{days_overdue} day(s) past its due date."
    )
    if kind == DunningKind.reminder:
        return (
            f"Hello,\n\n{common}\n\nThis is a payment reminder. If you have "
            "already paid, please ignore this email; your access continues "
            "unchanged.\n\n- Brightloop Billing\n"
        )
    if kind == DunningKind.final_notice:
        return (
            f"Hello,\n\n{common}\n\nThis is a final notice: without payment, "
            "the subscription will be suspended and access will end.\n\n"
            "- Brightloop Billing\n"
        )
    return (
        f"Hello,\n\n{common}\n\nThe subscription has now been suspended and "
        "service access has ended. Settle the outstanding invoice to "
        "reactivate.\n\n- Brightloop Billing\n"
    )


_SUBJECTS = {
    DunningKind.reminder: "Payment reminder",
    DunningKind.final_notice: "Final notice before suspension",
    DunningKind.suspend: "Subscription suspended - action needed",
}


def _dunning_sender() -> EmailSender:
    """The sender the ladder uses outside a request context (worker/CLI).

    Tests inject an in-memory sender via ``run_dunning_ladder(sender=...)``.
    """
    settings = get_settings()
    if settings.app_env == "test":
        return InMemoryEmailSender()
    from app.services.email import SmtpEmailSender

    return SmtpEmailSender(settings)


def run_dunning_ladder(
    session: Any,
    *,
    now: datetime | None = None,
    sender: EmailSender | None = None,
) -> dict[str, object]:
    """Advance the ladder for every overdue open invoice; returns stats."""
    now = now or datetime.now(UTC)
    schedule = parse_schedule(get_settings().dunning_schedule_days)
    sender = sender or _dunning_sender()
    stats: dict[str, int] = {"reminders_sent": 0, "final_notices": 0,
                             "suspensions": 0, "email_failures": 0}

    invoices = session.scalars(
        select(Invoice).where(Invoice.status == InvoiceStatus.open)
    ).all()
    for invoice in invoices:
        if invoice.due_date is None:
            continue
        days_overdue = (now - invoice.due_date).days
        if days_overdue < 0:
            continue
        subscription = session.get(Subscription, invoice.subscription_id)
        if subscription is None or subscription.status not in (
            SubscriptionStatus.active,
            SubscriptionStatus.past_due,
        ):
            continue

        for index, offset_days in enumerate(schedule):
            if days_overdue < offset_days:
                break  # schedule is strictly increasing
            kind = _kind_for_step(index, len(schedule))
            existing = session.scalar(
                select(DunningAttempt).where(
                    DunningAttempt.invoice_id == invoice.id,
                    DunningAttempt.attempt_number == index + 1,
                )
            )
            if existing is not None:
                continue  # step already taken; DB constraint backs this up

            email_sent = False
            customer = session.get(User, invoice.customer_id)
            customer_email = customer.email if customer is not None else None
            if customer_email:
                try:
                    sender.send(
                        to=str(customer_email),
                        subject=f"{_SUBJECTS[kind]}: invoice {invoice.number}",
                        body=_email_body(
                            kind=kind, invoice=invoice, days_overdue=days_overdue
                        ),
                    )
                    email_sent = True
                except Exception:
                    logger.exception(
                        "dunning_email_failed",
                        invoice_number=invoice.number,
                        kind=kind.value,
                    )
                finally:
                    # Delivery failures are counted (Phase 26 alerting) whether
                    # or not send() raises - SmtpEmailSender swallows its own.
                    increment_counter(
                        "bl_dunning_total",
                        kind=kind.value,
                        result="email_sent" if email_sent else "email_failed",
                    )
            if not email_sent:
                stats["email_failures"] += 1

            session.add(
                DunningAttempt(
                    invoice_id=invoice.id,
                    customer_id=invoice.customer_id,
                    attempt_number=index + 1,
                    kind=kind,
                    email_sent=email_sent,
                )
            )
            if kind == DunningKind.reminder:
                stats["reminders_sent"] += 1
            elif kind == DunningKind.final_notice:
                stats["final_notices"] += 1
            else:  # suspend
                assert_subscription_transition(
                    subscription.status, SubscriptionStatus.expired
                )
                subscription.status = SubscriptionStatus.expired
                stats["suspensions"] += 1
                logger.warning(
                    "dunning_subscription_suspended",
                    invoice_number=invoice.number,
                    subscription_id=str(subscription.id),
                    days_overdue=days_overdue,
                )

    logger.info("dunning_ladder_completed", **stats, ran_at=now.isoformat())
    return dict(stats)
