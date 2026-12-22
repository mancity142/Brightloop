"""Payments: manual records, gateway checkout, webhook application, refunds.

Payment application rules (one transaction):
- A payment applies only to an OPEN invoice; the invoice's ``amount_paid``
  advances and it becomes ``paid`` when fully covered.
- Overpayment is rejected (a recorded amount must not exceed the remaining due).
- A subscription flipped ``past_due`` by an overdue invoice returns to
  ``active`` when its open invoice is fully paid.
- ``(gateway, gateway_payment_id)`` is unique: a replayed webhook is answered
  200 without applying anything again (idempotency).

Refund rules (DECISIONS-028, one transaction):
- Staff record refunds against PAID invoices; the amount is allocated FIFO
  across the invoice's succeeded payments, one immutable ``Refund`` row per
  allocation, each with a sequential credit-note number (``CN-``).
- A payment fully covered by refunds flips to ``refunded``.
- Refunding the invoice's whole paid amount reopens it (``open``, no
  ``paid_at``); a partial refund leaves it ``paid`` with a recorded credit.
- Refunding more than the paid amount is rejected - money is never invented.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from datetime import datetime, timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
    ValidationError,
)
from app.core.metrics import increment_counter
from app.core.pagination import keyset_condition
from app.core.state_machine import assert_subscription_transition
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import (
    Payment,
    PaymentMethod,
    PaymentMethodKind,
    PaymentStatus,
    Refund,
)
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.billing_engine import (
    emit_subscription_status,
    has_other_overdue_invoice,
    invoice_event_data,
)
from app.services.credit_notes import already_refunded_total, attach_credit_note
from app.services.declines import CODE_TO_CLASS, classify_decline
from app.services.document_numbers import next_document_number
from app.services.gateways import (
    MANUAL_GATEWAY,
    get_gateway,
    verify_webhook_timestamp,
)
from app.services.revenue_recognition import RevenueRecognitionService
from app.services.webhooks import emit_event

logger = structlog.get_logger(__name__)

CREDIT_NOTE_PREFIX = "CN"


def _remaining_minor(invoice: Invoice) -> int:
    return invoice.total_minor - invoice.amount_paid_minor


def next_credit_note_number(session: Session) -> str:
    """Sequential credit-note number, guarded by a row lock on the counter."""
    return next_document_number(
        session, name="credit_note", prefix=CREDIT_NOTE_PREFIX, width=6
    )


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
        cursor: str | None = None,
    ) -> list[Payment]:
        stmt = select(Payment).order_by(
            Payment.created_at.desc(), Payment.id.desc()
        )
        if actor.role == UserRole.customer:
            customer_id = actor.id
        if invoice_id is not None:
            stmt = stmt.where(Payment.invoice_id == invoice_id)
        if customer_id is not None:
            stmt = stmt.where(Payment.customer_id == customer_id)
        if status is not None:
            stmt = stmt.where(Payment.status == status)
        condition = keyset_condition(Payment, Payment.created_at, cursor)
        if condition is not None:
            stmt = stmt.where(condition)
        return list(self._session.scalars(stmt.limit(limit).offset(offset)))

    def _load_invoice(self, invoice_id: uuid.UUID) -> Invoice:
        # Row lock (Phase 48): payments/refunds/webhooks mutate the invoice's
        # amount_paid, so concurrent writers must serialize or two payments
        # could both pass the remaining-due check.
        invoice = self._session.scalar(
            select(Invoice).where(Invoice.id == invoice_id).with_for_update()
        )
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
        payment_method: PaymentMethodKind = PaymentMethodKind.bank_transfer,
        payment_date: datetime | None = None,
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
            payment_method=payment_method,
            payment_date=payment_date or utcnow(),
            created_by_id=actor.id,
            succeeded_at=utcnow(),
        )
        self._session.add(payment)
        self._session.flush()
        self._apply(payment, invoice)
        increment_counter("bl_payments_total", gateway=MANUAL_GATEWAY, result="recorded")
        return payment

    # -- Gateway checkout --------------------------------------------------------

    def start_checkout(
        self, invoice_id: uuid.UUID, *, actor: User, gateway_name: str
    ) -> Payment:
        """Create a pending gateway payment for an open invoice.

        A per-invoice advisory lock makes two simultaneous checkout clicks
        cheap: the loser is told a checkout is already in progress instead of
        blocking on the invoice row lock and then creating a second Payment
        Link for the same balance (Phase 56).
        """
        acquired = self._session.scalar(
            select(
                func.pg_try_advisory_xact_lock(
                    func.hashtextextended(str(invoice_id), 0)
                )
            )
        )
        if not acquired:
            raise ConflictError(
                "A checkout for this invoice is already being created. Retry."
            )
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

    # -- Saved-method auto charge (Sprint 3) ------------------------------------

    def auto_charge_invoice(
        self,
        invoice_id: uuid.UUID,
        *,
        attempt: int = 1,
        payment_method_id: uuid.UUID | None = None,
    ) -> Payment | None:
        """Charge the customer's saved method for an open invoice.

        Idempotency is layered: the gateway receives
        ``inv_charge:{invoice_id}:{attempt}`` and this method first looks for a
        payment row already written for the same attempt, so a replayed dunning
        tick or billing retry never double-charges.

        Returns ``None`` when the customer has no saved method (nothing is
        charged and the invoice keeps following the manual/dunning path).
        """
        invoice = self._load_invoice(invoice_id)
        if invoice.status != InvoiceStatus.open:
            return None
        remaining = _remaining_minor(invoice)
        if remaining <= 0:
            return None

        marker = f"auto_charge:{attempt}"
        existing = self._session.scalar(
            select(Payment).where(
                Payment.invoice_id == invoice.id,
                Payment.note == marker,
            )
        )
        if existing is not None:
            return existing

        method = None
        if payment_method_id is not None:
            method = self._session.get(PaymentMethod, payment_method_id)
        else:
            from app.services.payment_methods import PaymentMethodService

            method = PaymentMethodService(self._session).default_for_customer(
                invoice.customer_id
            )
        if method is None:
            return None

        gateway = get_gateway(method.gateway)
        idempotency_key = f"inv_charge:{invoice.id}:{attempt}"
        result = gateway.charge_saved_method(
            amount_minor=remaining,
            currency=invoice.currency,
            payment_method_id=method.gateway_method_id,
            idempotency_key=idempotency_key,
            gateway_customer_id=method.gateway_customer_id,
        )
        succeeded = result.status == "succeeded"
        payment = Payment(
            invoice_id=invoice.id,
            customer_id=invoice.customer_id,
            gateway=gateway.name,
            gateway_payment_id=result.gateway_payment_id,
            amount_minor=remaining,
            currency=invoice.currency,
            status=(
                PaymentStatus.succeeded
                if succeeded
                else PaymentStatus.pending
                if result.status == "pending"
                else PaymentStatus.failed
            ),
            note=marker,
            payment_method=PaymentMethodKind.card,
            payment_date=utcnow(),
            succeeded_at=utcnow() if succeeded else None,
        )
        self._session.add(payment)
        self._session.flush()

        if succeeded:
            self._apply(payment, invoice)
            increment_counter(
                "bl_payments_total", gateway=gateway.name, result="auto_charged"
            )
            logger.info(
                "invoice_auto_charged",
                invoice_number=invoice.number,
                payment_id=str(payment.id),
                attempt=attempt,
            )
        elif result.status == "failed":
            self._record_decline(
                payment,
                gateway_name=gateway.name,
                decline_code=result.decline_code,
                decline_message=result.decline_message,
            )
            increment_counter(
                "bl_payments_total", gateway=gateway.name, result="auto_declined"
            )
            logger.info(
                "invoice_auto_charge_declined",
                invoice_number=invoice.number,
                decline_code=payment.decline_code,
                decline_class=payment.decline_class.value
                if payment.decline_class
                else None,
                attempt=attempt,
            )
        return payment

    # -- Webhooks ----------------------------------------------------------------

    def verify_webhook_signature(
        self,
        *,
        body: bytes,
        signature: str,
        timestamp: str | None = None,
    ) -> None:
        """Authenticate the generic/mock webhook.

        With a timestamp (the HTTP route always requires one, Phase 76) the
        signed payload is ``"<timestamp>.<raw body>"``, binding the timestamp
        to the signature so an attacker cannot freshen a captured replay. A
        missing timestamp keeps the legacy body-only contract for direct
        callers; stale timestamps are always rejected.
        """
        secret = get_settings().payment_webhook_secret.encode()
        signed = body if timestamp is None else f"{timestamp}.".encode() + body
        expected = hmac.new(secret, signed, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise ValidationError(
                "Invalid webhook signature.", details={"field": "X-Signature"}
            )
        verify_webhook_timestamp(timestamp, field="X-Webhook-Timestamp")

    def process_webhook(
        self,
        *,
        gateway_name: str,
        gateway_payment_id: str,
        amount_minor: int,
        status: str,
        decline_code: str | None = None,
        decline_message: str | None = None,
    ) -> Payment:
        """Apply a gateway callback.

        Replays (payments already succeeded) return the payment without
        applying anything again; the unique index on
        ``(gateway, gateway_payment_id)`` is the DB-level backstop. A decline
        reason is recorded once: a duplicate failure notification never
        overwrites the first code, so the row stays a faithful account of the
        attempt. A later success on the same link keeps the decline fields as
        history.
        """
        if gateway_name == MANUAL_GATEWAY:
            raise ValidationError(
                "Manual payments have no webhook.",
                details={"field": "gateway"},
            )
        get_gateway(gateway_name)  # unknown gateway -> ValidationError

        payment = self._session.scalar(
            select(Payment)
            .where(
                Payment.gateway == gateway_name,
                Payment.gateway_payment_id == gateway_payment_id,
            )
            .with_for_update()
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
            increment_counter("bl_webhooks_total", gateway=gateway_name, result="replay")
            return payment  # idempotent replay: nothing applied again
        if payment.status == PaymentStatus.refunded:
            logger.info(
                "webhook_replay_ignored_refunded",
                gateway=gateway_name,
                gateway_payment_id=gateway_payment_id,
            )
            increment_counter("bl_webhooks_total", gateway=gateway_name, result="replay")
            return payment  # refunded is terminal; never resurrect a refund
        if payment.status == PaymentStatus.unapplied:
            logger.info(
                "webhook_replay_ignored_unapplied",
                gateway=gateway_name,
                gateway_payment_id=gateway_payment_id,
            )
            increment_counter("bl_webhooks_total", gateway=gateway_name, result="replay")
            return payment  # the capture was recorded; never credit it later

        if status != "succeeded":
            if payment.status == PaymentStatus.failed:
                # A duplicate failure notification may be the first time we
                # see the reason (some gateways send a bare failure first), so
                # fill a missing code but never rewrite an existing one.
                if payment.decline_code is None and decline_code:
                    self._record_decline(
                        payment,
                        gateway_name=gateway_name,
                        decline_code=decline_code,
                        decline_message=decline_message,
                    )
                increment_counter(
                    "bl_webhooks_total", gateway=gateway_name, result="replay"
                )
                return payment  # duplicate failure notification
            payment.status = PaymentStatus.failed
            self._record_decline(
                payment,
                gateway_name=gateway_name,
                decline_code=decline_code,
                decline_message=decline_message,
            )
            increment_counter("bl_webhooks_total", gateway=gateway_name, result="failed")
            increment_counter("bl_payments_total", gateway=gateway_name, result="failed")
            return payment

        # Success. ``failed -> succeeded`` is allowed: gateways legitimately
        # report a declined first attempt and a later successful retry for
        # the same Payment Link (Phase 56 regression).
        payment.status = PaymentStatus.succeeded
        payment.succeeded_at = utcnow()
        invoice = self._load_invoice(payment.invoice_id)
        if invoice.status != InvoiceStatus.open:
            # The gateway captured real money, but another payment (or a
            # void) settled this invoice first. Record the capture without
            # crediting it: crediting would double-count the invoice.
            payment.status = PaymentStatus.unapplied
            marker = f"unapplied: invoice was {invoice.status.value} at capture"
            payment.note = f"{payment.note}; {marker}" if payment.note else marker
            emit_event(
                self._session,
                customer_id=invoice.customer_id,
                event_type="payment.unapplied",
                data={
                    "payment_id": str(payment.id),
                    "invoice_id": str(invoice.id),
                    "invoice_number": invoice.number,
                    "gateway": payment.gateway,
                    "amount_minor": payment.amount_minor,
                    "currency": invoice.currency,
                    "invoice_status": invoice.status.value,
                },
            )
            increment_counter(
                "bl_webhooks_total", gateway=gateway_name, result="unapplied"
            )
            increment_counter(
                "bl_payments_total", gateway=gateway_name, result="unapplied"
            )
            logger.warning(
                "payment_capture_unapplied",
                payment_id=str(payment.id),
                invoice_number=invoice.number,
                invoice_status=invoice.status.value,
            )
            return payment

        self._apply(payment, invoice, allow_overpay=True)
        increment_counter(
            "bl_webhooks_total", gateway=gateway_name, result="applied"
        )
        increment_counter(
            "bl_payments_total", gateway=gateway_name, result="applied"
        )
        return payment

    def _record_decline(
        self,
        payment: Payment,
        *,
        gateway_name: str,
        decline_code: str | None,
        decline_message: str | None,
    ) -> None:
        """Persist the gateway's reason once, bounded and classified.

        The code label on the counter is restricted to known codes so an
        arbitrary gateway string cannot create unbounded Prometheus series.
        """
        code = decline_code.strip()[:50] if decline_code else None
        message = decline_message.strip()[:500] if decline_message else None
        decline_class = classify_decline(code, message)
        if code is None and message is None and decline_class is None:
            return
        payment.decline_code = code
        payment.decline_message = message
        payment.decline_class = decline_class
        increment_counter(
            "bl_payment_declines_total",
            doc="Payment declines by gateway, class and known gateway code "
            "(unknown codes are labelled 'other').",
            gateway=gateway_name,
            decline_class=decline_class.value if decline_class else "unknown",
            code=code if code in CODE_TO_CLASS else "other",
        )

    # -- Application ----------------------------------------------------------------

    def _apply(
        self, payment: Payment, invoice: Invoice, *, allow_overpay: bool = False
    ) -> None:
        """Advance the invoice and settle the subscription state.

        ``allow_overpay`` is used for gateway captures only: the money is
        already real, so the invoice is credited up to its total and the
        excess is recorded on the payment note. Manual payments keep the
        strict "never overpay" rule (the staff member can correct the input).
        """
        remaining = _remaining_minor(invoice)
        applied = payment.amount_minor
        if applied > remaining:
            if not allow_overpay:
                raise UnprocessableError(
                    "Payment would overpay the invoice.",
                    details={"field": "amount_minor"},
                )
            applied = max(remaining, 0)
            overpayment = payment.amount_minor - applied
            marker = f"overpayment_minor={overpayment}"
            payment.note = f"{payment.note}; {marker}" if payment.note else marker
        invoice.amount_paid_minor += applied
        if invoice.amount_paid_minor >= invoice.total_minor:
            invoice.status = InvoiceStatus.paid
            invoice.paid_at = utcnow()
        emit_event(
            self._session,
            customer_id=invoice.customer_id,
            event_type="payment.recorded",
            data={
                "payment_id": str(payment.id),
                "invoice_id": str(invoice.id),
                "invoice_number": invoice.number,
                "customer_id": str(invoice.customer_id),
                "gateway": payment.gateway,
                "amount_minor": applied,
                "payment_amount_minor": payment.amount_minor,
                "currency": invoice.currency,
                "status": payment.status.value,
                "invoice_amount_paid_minor": invoice.amount_paid_minor,
            },
        )
        if invoice.status == InvoiceStatus.paid:
            emit_event(
                self._session,
                customer_id=invoice.customer_id,
                event_type="invoice.paid",
                data=invoice_event_data(invoice),
            )
            # ASC 606 / IFRS 15: cash collected is not necessarily revenue
            # earned. Freeze the straight-line schedule in the same
            # transaction that settles the invoice.
            RevenueRecognitionService(self._session).ensure_schedule(invoice)
        # Lock the subscription before reading its status (Phase 58): a
        # concurrent cancel/pause or billing cycle must not be overwritten
        # by this transition. The invoice is already locked above, so every
        # money writer uses the same invoice -> subscription order.
        subscription = self._session.scalar(
            select(Subscription)
            .where(Subscription.id == invoice.subscription_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            invoice.status == InvoiceStatus.paid
            and subscription is not None
            and subscription.status == SubscriptionStatus.past_due
            and not has_other_overdue_invoice(
                self._session,
                subscription_id=subscription.id,
                exclude_invoice_id=invoice.id,
            )
        ):
            # Only clear past_due when this payment settles the LAST overdue
            # invoice. Paying one of two overdue invoices leaves the account
            # delinquent; flipping active would briefly re-open self-service
            # plan changes and then flip back on the next cycle (Phase 49).
            previous_status = subscription.status
            assert_subscription_transition(
                subscription.status, SubscriptionStatus.active
            )
            subscription.status = SubscriptionStatus.active
            emit_subscription_status(
                self._session, subscription, previous=previous_status
            )
        logger.info(
            "payment_applied",
            payment_id=str(payment.id),
            invoice_number=invoice.number,
            amount_minor=payment.amount_minor,
            invoice_status=invoice.status.value,
        )

    # -- Refunds (DECISIONS-028) ----------------------------------------------

    def _refunded_per_payment(self, payment_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not payment_ids:
            return {}
        rows = self._session.execute(
            select(Refund.payment_id, func.coalesce(func.sum(Refund.amount_minor), 0))
            .where(Refund.payment_id.in_(payment_ids))
            .group_by(Refund.payment_id)
        ).all()
        return {payment_id: int(total) for payment_id, total in rows}

    def _payments_for_refund(self, invoice: Invoice, payment_id: uuid.UUID | None) -> list[Payment]:
        stmt = (
            select(Payment)
            .where(
                Payment.invoice_id == invoice.id,
                Payment.status.in_((PaymentStatus.succeeded, PaymentStatus.refunded)),
            )
            .order_by(Payment.succeeded_at.asc(), Payment.created_at.asc())
        )
        if payment_id is not None:
            stmt = stmt.where(Payment.id == payment_id)
        return list(self._session.scalars(stmt))

    def record_refund(
        self,
        invoice_id: uuid.UUID,
        *,
        actor: User,
        amount_minor: int,
        reason: str | None,
        payment_id: uuid.UUID | None = None,
    ) -> list[Refund]:
        """Record a refund against a paid invoice (staff-only, one transaction).

        The amount is allocated FIFO across the invoice's succeeded payments;
        each allocation becomes one immutable ``Refund`` row with its own
        credit-note number. Returns every allocation created.
        """
        if amount_minor <= 0:
            raise ValidationError(
                "Refund amount must be positive.", details={"field": "amount_minor"}
            )
        invoice = self._load_invoice(invoice_id)
        if invoice.status != InvoiceStatus.paid:
            raise ConflictError(
                f"Refunds are only possible on paid invoices "
                f"(invoice is {invoice.status.value})."
            )

        candidate_payments = self._payments_for_refund(invoice, payment_id)
        if payment_id is not None and not candidate_payments:
            raise NotFoundError(
                "Payment not found for this invoice, or not refundable."
            )

        refunded_per_payment = self._refunded_per_payment(
            [payment.id for payment in candidate_payments]
        )
        room_total = sum(
            payment.amount_minor - refunded_per_payment.get(payment.id, 0)
            for payment in candidate_payments
        )
        # Refund room is defined by money still captured on this invoice, not
        # by a lifetime sum of refunds (Phase 76). A lifetime cap wrongly
        # blocked refunding a legitimate second payment after an earlier full
        # refund and re-payment. Allocation is bounded per payment below, so
        # the ledger can never be refunded beyond what was captured.
        if amount_minor > room_total:
            raise UnprocessableError(
                "Refund exceeds the refundable amount.",
                details={
                    "field": "amount_minor",
                    "requested_minor": amount_minor,
                    "refundable_minor": room_total,
                },
            )

        now = utcnow()
        already_refunded = already_refunded_total(self._session, invoice.id)
        refunds: list[Refund] = []
        remaining = amount_minor
        for payment in candidate_payments:
            if remaining <= 0:
                break
            room = payment.amount_minor - refunded_per_payment.get(payment.id, 0)
            if room <= 0:
                continue
            take = min(room, remaining)
            refund = Refund(
                number=next_credit_note_number(self._session),
                invoice_id=invoice.id,
                payment_id=payment.id,
                customer_id=invoice.customer_id,
                gateway=payment.gateway,
                gateway_payment_id=payment.gateway_payment_id,
                amount_minor=take,
                currency=invoice.currency,
                reason=reason,
                created_by_id=actor.id,
                created_at=now,
            )
            # Gateway-captured money must be returned through the gateway.
            # The credit-note number is the idempotency key, so a retried
            # refund request returns the same gateway refund.
            if payment.gateway != MANUAL_GATEWAY and payment.gateway_payment_id:
                gateway = get_gateway(payment.gateway)
                result = gateway.refund_payment(
                    gateway_payment_id=payment.gateway_payment_id,
                    amount_minor=take,
                    idempotency_key=f"refund:{refund.number}",
                )
                refund.gateway_refund_id = result.gateway_refund_id
            # Build the immutable document BEFORE adding the row: the credit
            # note is written once, and a refund row that was already flushed
            # without its snapshot could not be updated afterwards (the
            # database trigger freezes it).
            attach_credit_note(
                self._session,
                invoice,
                refund,
                already_refunded_minor=already_refunded,
            )
            self._session.add(refund)
            refunds.append(refund)
            refunded_per_payment[payment.id] = (
                refunded_per_payment.get(payment.id, 0) + take
            )
            if refunded_per_payment[payment.id] >= payment.amount_minor:
                payment.status = PaymentStatus.refunded
                payment.refunded_at = now
            remaining -= take
            already_refunded += take
            self._session.flush()
            # Partial refund: reduce the contract value and re-amortize the
            # remaining schedule prospectively in the same transaction. A
            # full refund deletes the schedule below instead.
            RevenueRecognitionService(self._session).adjust_for_refund(
                invoice, refund, at=now
            )

        self._session.flush()
        # Reopen only when no succeeded payment remains (Phase 76). Using
        # lifetime refund history reopened an invoice during a partial refund
        # of a fresh re-payment after an earlier full refund. The payment
        # rows are the authority: a succeeded row still holds captured money.
        remaining_succeeded = self._session.scalar(
            select(func.count())
            .select_from(Payment)
            .where(
                Payment.invoice_id == invoice.id,
                Payment.status == PaymentStatus.succeeded,
            )
        ) or 0
        if int(remaining_succeeded) == 0:
            # Everything captured has been refunded: the money is back with
            # the customer and the debt is restored. Give the reopened invoice
            # a FRESH due date: keeping the original one (often long past)
            # would make the next cycle mark past_due and the same dunning
            # tick could suspend the customer (Phase 49).
            invoice.status = InvoiceStatus.open
            invoice.paid_at = None
            invoice.amount_paid_minor = 0
            invoice.due_date = now + timedelta(days=get_settings().invoice_due_days)
            # Recognized revenue attached to cash that has now been returned
            # must not remain on the books.
            RevenueRecognitionService(self._session).reverse_schedule(invoice.id)
        self._session.flush()
        emit_event(
            self._session,
            customer_id=invoice.customer_id,
            event_type="refund.recorded",
            data={
                "invoice_id": str(invoice.id),
                "invoice_number": invoice.number,
                "customer_id": str(invoice.customer_id),
                "amount_minor": amount_minor,
                "currency": invoice.currency,
                "refund_ids": [str(refund.id) for refund in refunds],
                "credit_note_numbers": [refund.number for refund in refunds],
                "invoice_status": invoice.status.value,
            },
        )
        logger.info(
            "refund_recorded",
            invoice_number=invoice.number,
            amount_minor=amount_minor,
            allocations=[str(r.id) for r in refunds],
            invoice_status=invoice.status.value,
        )
        increment_counter("bl_refunds_total", result="recorded", doc="Refunds recorded.")
        return refunds

    def list_refunds(
        self,
        *,
        actor: User,
        invoice_id: uuid.UUID | None,
        customer_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> list[Refund]:
        stmt = select(Refund).order_by(Refund.created_at.desc())
        if actor.role == UserRole.customer:
            stmt = stmt.where(Refund.customer_id == actor.id)
        else:
            if invoice_id is not None:
                stmt = stmt.where(Refund.invoice_id == invoice_id)
            if customer_id is not None:
                stmt = stmt.where(Refund.customer_id == customer_id)
        stmt = stmt.limit(limit).offset(offset)
        return list(self._session.scalars(stmt))

    def get_refund(self, refund_id: uuid.UUID, *, actor: User) -> Refund:
        refund = self._session.get(Refund, refund_id)
        if refund is None:
            raise NotFoundError("Refund not found.")
        if actor.role == UserRole.customer and refund.customer_id != actor.id:
            raise PermissionDeniedError("This refund belongs to another customer.")
        return refund
