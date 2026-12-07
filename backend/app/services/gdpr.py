"""GDPR/DPDP data tooling (Stage D Phase 28): export + erasure.

Export: the data subject's personal data as one structured JSON document
(profile, subscriptions, invoices with line items, payments, refunds,
dunning attempts, metered usage, churn risk snapshots). Self-service for the
authenticated user; admins can export any user's data for a handled request.

Erasure: honest **anonymization, not deletion**. Financial records
(invoices, payments, refunds) must be retained for tax/accounting
(GDPR Art. 17(3)(b)) and their foreign keys are RESTRICT. So erasure:

- replaces the email with an anonymized placeholder (``deleted+<id>@invalid``)
  and blanks the full name;
- makes the password unusable and marks the account inactive;
- deletes the user's password-reset tokens (pure auth data, no retention
  duty);
- revokes every issued session server-side (user-wide revocation cutoff).

The business rows survive, but they now point at an anonymized user:
the data subject's personal data is gone, the books stay intact. This is
stated openly in docs/OPERATIONS.md and docs/DECISIONS.md.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import structlog
from sqlalchemy import delete, select, text

from app.core.errors import ConflictError, PermissionDeniedError, ValidationError
from app.core.session_revocation import RevocationStore
from app.models.churn import ChurnRiskSnapshot
from app.models.dunning import DunningAttempt
from app.models.invoices import Invoice, InvoiceLineItem
from app.models.payments import Payment, Refund
from app.models.subscriptions import Subscription
from app.models.usage import UsageEvent
from app.models.user import PasswordResetToken, User, UserRole
from app.models.webhooks import WebhookDelivery, WebhookEndpoint, WebhookEvent
from app.services.consents import consent_history

logger = structlog.get_logger(__name__)

# RFC 2606 documents example.com as reserved; it is never deliverable, yet
# stays syntactically valid for pydantic's EmailStr (special-use TLDs like
# .invalid are rejected by email-validator outright).
ANONYMIZED_DOMAIN = "erased.example.com"


def _serialize_user(user: User) -> dict[str, Any]:
    return {
        "id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role.value,
        "is_active": user.is_active,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def _serialize_invoice(session: Any, invoice: Invoice) -> dict[str, Any]:
    lines = session.scalars(
        select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice.id)
    ).all()
    return {
        "id": str(invoice.id),
        "number": invoice.number,
        "status": invoice.status.value,
        "currency": invoice.currency,
        "period_start": invoice.period_start.isoformat() if invoice.period_start else None,
        "period_end": invoice.period_end.isoformat() if invoice.period_end else None,
        "issued_at": invoice.issued_at.isoformat() if invoice.issued_at else None,
        "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
        "subtotal_minor": invoice.subtotal_minor,
        "discount_minor": invoice.discount_minor,
        "tax_minor": invoice.tax_minor,
        "total_minor": invoice.total_minor,
        "amount_paid_minor": invoice.amount_paid_minor,
        "line_items": [
            {
                "description": li.description,
                "quantity": li.quantity,
                "unit_amount_minor": li.unit_amount_minor,
            }
            for li in lines
        ],
    }


def export_customer_data(session: Any, user: User) -> dict[str, Any]:
    """Everything this platform stores about ``user``, as plain JSON data."""
    subscriptions = session.scalars(
        select(Subscription)
        .where(Subscription.customer_id == user.id)
        .order_by(Subscription.created_at)
    ).all()
    invoices = session.scalars(
        select(Invoice)
        .where(Invoice.customer_id == user.id)
        .order_by(Invoice.issued_at)
    ).all()
    payments = session.scalars(
        select(Payment)
        .where(Payment.customer_id == user.id)
        .order_by(Payment.created_at)
    ).all()
    refunds = session.scalars(
        select(Refund)
        .where(Refund.customer_id == user.id)
        .order_by(Refund.created_at)
    ).all()
    attempts = session.scalars(
        select(DunningAttempt)
        .where(DunningAttempt.customer_id == user.id)
        .order_by(DunningAttempt.created_at)
    ).all()
    usage = session.scalars(
        select(UsageEvent)
        .where(UsageEvent.customer_id == user.id)
        .order_by(UsageEvent.occurred_at)
    ).all()
    churn_snapshots = session.scalars(
        select(ChurnRiskSnapshot)
        .where(ChurnRiskSnapshot.customer_id == user.id)
        .order_by(ChurnRiskSnapshot.snapshot_date)
    ).all()
    return {
        "subject": _serialize_user(user),
        "generated_at_note": "Amounts are integer minor units of the stated ISO currency.",
        "subscriptions": [
            {
                "id": str(s.id),
                "status": s.status.value,
                "currency": s.currency,
                "quantity": s.quantity,
                "unit_amount_minor": s.unit_amount_minor,
                "current_period_end": s.current_period_end.isoformat()
                if s.current_period_end
                else None,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in subscriptions
        ],
        "invoices": [_serialize_invoice(session, i) for i in invoices],
        "payments": [
            {
                "id": str(p.id),
                "invoice_id": str(p.invoice_id),
                "gateway": p.gateway,
                "gateway_payment_id": p.gateway_payment_id,
                "amount_minor": p.amount_minor,
                "currency": p.currency,
                "status": p.status.value,
                "created_at": p.created_at.isoformat() if p.created_at else None,
                "succeeded_at": p.succeeded_at.isoformat() if p.succeeded_at else None,
            }
            for p in payments
        ],
        "refunds": [
            {
                "id": str(r.id),
                "invoice_id": str(r.invoice_id),
                "number": r.number,
                "amount_minor": r.amount_minor,
                "currency": r.currency,
                "reason": r.reason,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in refunds
        ],
        "dunning_attempts": [
            {
                "invoice_id": str(a.invoice_id),
                "attempt_number": a.attempt_number,
                "kind": a.kind.value,
                "email_queued": a.email_queued,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in attempts
        ],
        # Metered usage (Phase 63) is the subject's data too: the raw
        # measurements behind any future usage-based charge.
        "usage": [
            {
                "subscription_id": str(u.subscription_id),
                "metric_key": u.metric_key,
                "quantity": u.quantity,
                "occurred_at": u.occurred_at.isoformat(),
                "recorded_at": u.recorded_at.isoformat() if u.recorded_at else None,
                "source": u.source,
            }
            for u in usage
        ],
        # Churn profiling (Phase 64) is derived personal data: the subject is
        # entitled to see the score and the factors that produced it.
        "churn_risk": [
            {
                "snapshot_date": s.snapshot_date.isoformat(),
                "score": s.score,
                "tier": s.tier.value,
                "factors": s.factors,
                "action": s.action,
            }
            for s in churn_snapshots
        ],
        # Consent history is personal data too (Phase 36): the subject's
        # grant/withdraw events, in the same append-only form the ledger
        # stores them.
        "consents": [
            {
                "consent_type": c.consent_type.value,
                "granted": c.granted,
                "source": c.source,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in consent_history(session, user_id=user.id)
        ],
    }


def anonymized_email(user: User) -> str:
    """A stable, clearly-invalid placeholder replacing the real address."""
    return f"deleted+{user.id}@{ANONYMIZED_DOMAIN}"


def erase_customer(
    session: Any,
    user: User,
    *,
    revocation_store: RevocationStore,
) -> dict[str, Any]:
    """Anonymize the data subject; keep the financial records (see module doc)."""
    if user.role == UserRole.admin:
        # Policy: admin accounts are operator accounts, not customer data
        # subjects on this platform; erasing one would also break ops access.
        # An admin whose personal data must be erased should be removed by a
        # fellow admin after demotion - documented, not silently refused.
        raise ValidationError(
            "Admin accounts cannot be erased through the data-subject flow.",
            details={"field": "role"},
        )
    if not user.is_active and user.email.startswith("deleted+"):
        raise ConflictError("This account is already anonymized.")

    now_epoch = time.time()
    revocation_store.revoke_all_for_user(
        user_id=str(user.id), before_epoch=now_epoch, ttl_seconds=60.0
    )
    session.execute(
        delete(PasswordResetToken).where(PasswordResetToken.user_id == user.id)
    )
    # Webhook configuration and payload history are the customer's data (the
    # payload carries invoice/payment facts tied to this account). Erasure
    # removes both; deliveries disappear through the foreign-key cascade.
    session.execute(
        delete(WebhookDelivery).where(
            WebhookDelivery.endpoint_id.in_(
                select(WebhookEndpoint.id).where(
                    WebhookEndpoint.customer_id == user.id
                )
            )
        )
    )
    session.execute(
        delete(WebhookEvent).where(WebhookEvent.customer_id == user.id)
    )
    session.execute(
        delete(WebhookEndpoint).where(WebhookEndpoint.customer_id == user.id)
    )
    # Churn risk is profiling data, not a financial record: unlike invoices and
    # usage it has no retention duty, so erasure deletes it outright rather
    # than keeping an anonymized trail.
    session.execute(
        delete(ChurnRiskSnapshot).where(ChurnRiskSnapshot.customer_id == user.id)
    )
    # Metered usage survives erasure for the same reason invoices do: once
    # usage-based billing ships, those rows are the evidence behind a charge.
    # They carry no identity beyond the subscription/customer link, which now
    # points at the anonymized account.
    # The original email never appears in logs: only its domain is kept.
    previous_email_domain = user.email.rsplit("@", 1)[-1]
    user.email = anonymized_email(user)
    user.full_name = ""
    # An unusable verifier: no login can ever succeed against it.
    user.password_hash = f"!erased:{uuid.uuid4()}"
    user.is_active = False

    # Issued invoice PDFs are immutable financial documents, but the customer
    # block inside the snapshot is personal data. Replace it in place so a
    # retained invoice no longer carries the erased identity (Phase 56).
    # Phase 74 makes the database reject snapshot rewrites, so erasure sets the
    # transaction-local opt-in that the immutability trigger recognises. The
    # setting dies with this transaction; no other path turns it on.
    session.execute(
        text("SELECT set_config('app.invoice_snapshot_erasure', 'on', true)")
    )
    for invoice in session.scalars(
        select(Invoice).where(Invoice.customer_id == user.id)
    ):
        snapshot = invoice.billing_snapshot
        if not isinstance(snapshot, dict):
            continue
        snapshot = dict(snapshot)
        snapshot["customer"] = {
            **(snapshot.get("customer") or {}),
            "name": "Erased customer",
            "email": user.email,
        }
        invoice.billing_snapshot = snapshot
    session.flush()
    logger.warning(
        "gdpr_customer_erased",
        user_id=str(user.id),
        previous_email_domain=previous_email_domain,
    )
    return {
        "user_id": str(user.id),
        "anonymized_email": user.email,
        "sessions_revoked": True,
        "reset_tokens_deleted": True,
        "note": "Financial records retained (tax/accounting duty) but now "
        "reference an anonymized user.",
    }


def require_self_or_admin(*, actor: User, target: User) -> None:
    """A user may act on their own data; admins on anyone's."""
    if actor.id != target.id and actor.role != UserRole.admin:
        raise PermissionDeniedError("You may only access your own data.")
