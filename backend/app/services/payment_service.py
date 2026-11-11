"""Payments: manual records, gateway checkout and webhook application.

Payment application rules (one transaction):
- A payment applies only to an OPEN invoice; the invoice's ``amount_paid``
  advances and it becomes ``paid`` when fully covered.
- Overpayment is rejected (a recorded amount must not exceed the remaining due).
- A subscription flipped ``past_due`` by an overdue invoice returns to
  ``active`` when its open invoice is fully paid.
- ``(gateway, gateway_payment_id)`` is unique: a replayed webhook is answered
  200 without applying anything again (idempotency).
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from datetime import UTC, datetime

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
    ValidationError,
)
from app.core.state_machine import assert_subscription_transition
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.gateways import MANUAL_GATEWAY, get_gateway

logger = structlog.get_logger(__name__)


def _remaining_minor(invoice: Invoice) -> int:
    return invoice.total_minor - invoice.amount_paid_minor


class PaymentService:
    def __init__(self, session: Session) -> None:
        self._session = session

    # -- Lookup ---------------------------------------------------------------

    def get_payment(self, payment_id: uuid.UUID, *, actor: User) -> Payment:
        payment = self._session.get(Payment, payment_id)
        if payment is None:
            raise NotFoundError("Payment not found.")
        if actor.role == UserRole.customer and payment.customer_id != actor.id:
            raise PermissionDeniedError("This payment belongs to another customer.")
        return payment

    def list_payments(
        self,
        *,
        actor: User,
        invoice_id: uuid.UUID | None,
        customer_id: uuid.UUID | None,
        status: PaymentStatus | None,
        limit: int,
        offset: int,
    ) -> list[Payment]:
        stmt = select(Payment).order_by(Payment.created_at.desc())
        if actor.role == UserRole.customer:
            customer_id = actor.id
        if invoice_id is not None:
            stmt = stmt.where(Payment.invoice_id == invoice_id)
        if customer_id is not None:
            stmt = stmt.where(Payment.customer_id == customer_id)
        if status is not None:
            stmt = stmt.where(Payment.status == status)
        return list(self._session.scalars(stmt.limit(limit).offset(offset)))

    def _load_invoice(self, invoice_id: uuid.UUID) -> Invoice:
        invoice = self._session.get(Invoice, invoice_id)
        if invoice is None:
            raise NotFoundError("Invoice not found.")
        return invoice

    def _authorize_invoice_access(self, invoice: Invoice, *, actor: User) -> None:
        if actor.role == UserRole.customer and invoice.customer_id != actor.id:
            raise PermissionDeniedError("This invoice belongs to another customer.")

    # -- Manual payments (staff) -----------------------------------------------

    def record_manual(
        self,
        invoice_id: uuid.UUID,
        *,
        actor: User,
        amount_minor: int,
        note: str | None,
    ) -> Payment:
        """Staff records an off-platform payment (cash, bank transfer, ...)."""
        if actor.role == UserRole.customer:
            raise PermissionDeniedError(
                "Customers cannot record manual payments; use checkout."
            )
        invoice = self._load_invoice(invoice_id)
        if invoice.status != InvoiceStatus.open:
            raise ConflictError(
                f"Payments can only be recorded on open invoices "
                f"(invoice is {invoice.status.value})."
            )
        if amount_minor <= 0:
            raise ValidationError(
                "Payment amount must be positive.",
                details={"field": "amount_minor"},
            )
        remaining = _remaining_minor(invoice)
        if amount_minor > remaining:
            raise UnprocessableError(
                f"Payment exceeds the remaining due ({remaining} minor units).",
                details={"field": "amount_minor"},
            )
        payment = Payment(
            invoice_id=invoice.id,
            customer_id=invoice.customer_id,
            gateway=MANUAL_GATEWAY,
            gateway_payment_id=None,
            amount_minor=amount_minor,
            currency=invoice.currency,
            status=PaymentStatus.succeeded,
            note=note,
            created_by_id=actor.id,
            succeeded_at=datetime.now(UTC),
        )
        self._session.add(payment)
        self._session.flush()
        self._apply(payment, invoice)
        return payment

    # -- Gateway checkout --------------------------------------------------------

    def start_checkout(
        self, invoice_id: uuid.UUID, *, actor: User, gateway_name: str
    ) -> Payment:
        """Create a pending gateway payment for an open invoice."""
        invoice = self._load_invoice(invoice_id)
        self._authorize_invoice_access(invoice, actor=actor)
        if invoice.status != InvoiceStatus.open:
            raise ConflictError(
                f"Checkout is only possible on open invoices "
                f"(invoice is {invoice.status.value})."
            )
        if _remaining_minor(invoice) <= 0:
            raise ConflictError("This invoice has no remaining balance.")
        gateway = get_gateway(gateway_name)
        remaining = _remaining_minor(invoice)
        intent = gateway.create_intent(invoice, amount_minor=remaining)
        payment = Payment(
            invoice_id=invoice.id,
            customer_id=invoice.customer_id,
            gateway=gateway.name,
            gateway_payment_id=intent.gateway_payment_id,
            amount_minor=remaining,
            currency=invoice.currency,
            status=PaymentStatus.pending,
        )
        self._session.add(payment)
        self._session.flush()
        self._session.info["checkout_url"] = intent.checkout_url
        return payment

    # -- Webhooks ----------------------------------------------------------------

    def verify_webhook_signature(self, *, body: bytes, signature: str) -> None:
        expected = hmac.new(
            get_settings().payment_webhook_secret.encode(), body, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise ValidationError(
                "Invalid webhook signature.", details={"field": "X-Signature"}
            )

    def process_webhook(
        self,
        *,
        gateway_name: str,
        gateway_payment_id: str,
        amount_minor: int,
        status: str,
    ) -> Payment:
        """Apply a gateway callback.

        Replays (payments already succeeded) return the payment without
        applying anything again; the unique index on
        ``(gateway, gateway_payment_id)`` is the DB-level backstop.
        """
        if gateway_name == MANUAL_GATEWAY:
            raise ValidationError(
                "Manual payments have no webhook.",
                details={"field": "gateway"},
            )
        get_gateway(gateway_name)  # unknown gateway -> ValidationError

        payment = self._session.scalar(
            select(Payment).where(
                Payment.gateway == gateway_name,
                Payment.gateway_payment_id == gateway_payment_id,
            )
        )
        if payment is None:
            # Payment not created through checkout: we cannot know which
            # invoice it targets, so we refuse rather than guess.
            raise NotFoundError(
                "Unknown gateway payment reference. Create the payment via "
                "checkout first."
            )
        if payment.amount_minor != amount_minor:
            raise ValidationError(
                "Webhook amount does not match the recorded payment.",
                details={"field": "amount_minor"},
            )
        if payment.status == PaymentStatus.succeeded:
            logger.info(
                "webhook_replay_ignored",
                gateway=gateway_name,
                gateway_payment_id=gateway_payment_id,
            )
            return payment  # idempotent replay: nothing applied again
        if payment.status == PaymentStatus.failed:
            raise ConflictError("This payment attempt already failed.")

        if status != "succeeded":
            payment.status = PaymentStatus.failed
            return payment

        payment.status = PaymentStatus.succeeded
        payment.succeeded_at = datetime.now(UTC)
        invoice = self._load_invoice(payment.invoice_id)
        if invoice.status != InvoiceStatus.open:
            raise ConflictError(
                f"Invoice is {invoice.status.value}; payment cannot apply."
            )
        self._apply(payment, invoice)
        return payment

    # -- Application ----------------------------------------------------------------

    def _apply(self, payment: Payment, invoice: Invoice) -> None:
        """Advance the invoice and settle the subscription state."""
        if payment.amount_minor > _remaining_minor(invoice):
            raise UnprocessableError(
                "Payment would overpay the invoice.",
                details={"field": "amount_minor"},
            )
        invoice.amount_paid_minor += payment.amount_minor
        if invoice.amount_paid_minor >= invoice.total_minor:
            invoice.status = InvoiceStatus.paid
            invoice.paid_at = datetime.now(UTC)
        subscription = self._session.get(Subscription, invoice.subscription_id)
        if (
            invoice.status == InvoiceStatus.paid
            and subscription is not None
            and subscription.status == SubscriptionStatus.past_due
        ):
            assert_subscription_transition(
                subscription.status, SubscriptionStatus.active
            )
            subscription.status = SubscriptionStatus.active
        logger.info(
            "payment_applied",
            payment_id=str(payment.id),
            invoice_number=invoice.number,
            amount_minor=payment.amount_minor,
            invoice_status=invoice.status.value,
        )
