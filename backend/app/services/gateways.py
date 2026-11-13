"""Payment gateway abstraction.

``mock`` is the deterministic dev/test gateway. ``razorpay`` is a real
adapter against Razorpay's Payment Links API (hosted checkout page; the
gateway calls back via signed webhooks). ``stripe`` is intentionally not
implemented and says so - the adapters never silently pretend to charge
(DECISIONS-027).

The Razorpay adapter talks HTTP through an injectable ``httpx.Client``
(default: a real client); tests inject ``httpx.MockTransport`` and assert
on the exact request bytes. No network access in unit tests.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any, Protocol

import httpx
import structlog

from app.core.config import get_settings
from app.core.errors import GatewayError, ValidationError
from app.models.invoices import Invoice

logger = structlog.get_logger(__name__)

RAZORPAY_API_BASE = "https://api.razorpay.com/v1"
RAZORPAY_TIMEOUT_SECONDS = 15.0


class PaymentIntent(Protocol):
    gateway_payment_id: str
    checkout_url: str | None


class MockPaymentIntent:
    def __init__(self, gateway_payment_id: str, checkout_url: str | None) -> None:
        self.gateway_payment_id = gateway_payment_id
        self.checkout_url = checkout_url


class PaymentGateway(Protocol):
    name: str

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent: ...


class MockGateway:
    """Deterministic test gateway: intents are created, captures arrive via
    the mock webhook (``POST /webhooks/mock``) or auto-succeed in tests."""

    name = "mock"

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent:
        from secrets import token_hex

        return MockPaymentIntent(
            gateway_payment_id=f"mockpay_{token_hex(12)}",
            checkout_url=f"/mock-checkout/{invoice.number}",
        )


class RazorpayGateway:
    """Real Razorpay adapter via Payment Links (hosted checkout page).

    ``create_intent`` creates a Razorpay payment link for the invoice
    amount; the customer pays on Razorpay's hosted page, and Razorpay
    calls ``POST /webhooks/razorpay`` with an HMAC-SHA256 signature over
    the raw body (verified with ``RAZORPAY_WEBHOOK_SECRET``).

    ``http`` is injectable for tests (``httpx.MockTransport``). When
    ``None`` a real client is created lazily.
    """

    name = "razorpay"

    def __init__(
        self, key_id: str = "", key_secret: str = "", http: httpx.Client | None = None
    ) -> None:
        self._key_id = key_id
        self._key_secret = key_secret
        self._http = http

    def _client(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(
                base_url=RAZORPAY_API_BASE,
                timeout=RAZORPAY_TIMEOUT_SECONDS,
            )
        return self._http

    def _auth_headers(self) -> dict[str, str]:
        """Basic auth per request (not client-level) so the request carries
        its credentials even when the client is injected by tests."""
        token = base64.b64encode(
            f"{self._key_id}:{self._key_secret}".encode()
        ).decode()
        return {"Authorization": f"Basic {token}"}

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent:
        settings = get_settings()
        if not self._key_id or not self._key_secret:
            raise ValidationError(
                "Razorpay gateway is not configured (missing RAZORPAY_KEY_ID/SECRET)."
            )
        if not settings.razorpay_webhook_secret:
            raise ValidationError(
                "Razorpay gateway requires RAZORPAY_WEBHOOK_SECRET so the "
                "payment callbacks can be authenticated."
            )
        payload: dict[str, Any] = {
            "amount": amount_minor,
            "currency": invoice.currency,
            "accept_partial": False,
            "reference_id": invoice.number,
            "description": f"Invoice {invoice.number}",
            "notes": {"invoice_id": str(invoice.id)},
            # The app itself hands the customer the payment URL; Razorpay
            # should not send its own reminders/notifications. Customer
            # details are omitted (notify is off; the link is sufficient).
            "notify": {"sms": False, "email": False},
            "reminder_enable": False,
        }
        try:
            resp = self._client().post(
                "/payment_links", json=payload, headers=self._auth_headers()
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"Razorpay API unreachable: {exc}") from exc
        if resp.status_code >= 400:
            detail = self._error_detail(resp)
            logger.warning("razorpay_create_intent_failed", status=resp.status_code)
            raise GatewayError(f"Razorpay rejected the payment link request: {detail}")
        data = resp.json()
        link_id = data.get("id")
        checkout_url = data.get("short_url")
        if not link_id or not checkout_url:
            raise GatewayError("Razorpay returned an unexpected payment link response.")
        return MockPaymentIntent(
            gateway_payment_id=link_id, checkout_url=checkout_url
        )

    @staticmethod
    def _error_detail(resp: httpx.Response) -> str:
        try:
            err = resp.json().get("error", {})
            return str(err.get("description") or err.get("message") or resp.text[:200])
        except ValueError:
            return resp.text[:200]


class StripeGateway:
    name = "stripe"

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent:
        # Honest message: this is not a configuration problem.
        raise ValidationError(
            "The Stripe adapter is not implemented in this build; use the "
            "mock gateway in development."
        )


_GATEWAYS: dict[str, PaymentGateway] = {
    "mock": MockGateway(),
    "razorpay": RazorpayGateway(
        key_id=get_settings().razorpay_key_id,
        key_secret=get_settings().razorpay_key_secret,
    ),
    "stripe": StripeGateway(),
}

MANUAL_GATEWAY = "manual"


def get_gateway(name: str) -> PaymentGateway:
    gateway = _GATEWAYS.get(name)
    if gateway is None:
        raise ValidationError(
            f"Unknown gateway {name!r}.", details={"field": "gateway"}
        )
    return gateway


def set_razorpay_gateway(gateway: RazorpayGateway) -> None:
    """Replace the Razorpay adapter (tests inject a mock-transport client)."""
    _GATEWAYS["razorpay"] = gateway


def verify_razorpay_signature(body: bytes, signature: str) -> None:
    """Authenticate a Razorpay webhook: HMAC-SHA256(raw body, webhook secret)
    in ``X-Razorpay-Signature`` (hex)."""
    secret = get_settings().razorpay_webhook_secret
    if not secret:
        raise ValidationError(
            "RAZORPAY_WEBHOOK_SECRET is not configured; cannot authenticate "
            "Razorpay webhooks."
        )
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise ValidationError(
            "Invalid webhook signature.", details={"field": "X-Razorpay-Signature"}
        )


def parse_razorpay_webhook(body: bytes) -> tuple[str, int, str]:
    """Normalize a Razorpay webhook to ``(gateway_payment_id, amount_minor,
    status)`` for :meth:`PaymentService.process_webhook`.

    Supported events (the ones a Payment Links integration produces):
    ``payment_link.paid`` / ``payment_link.expired`` (entity is the link) and
    ``payment.captured`` / ``payment.failed`` (entity is the payment, whose
    ``payment_link`` field references the link we stored).
    """
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise ValidationError("Malformed webhook body.") from exc
    event = data.get("event", "")
    payload = data.get("payload", {}) or {}
    if event.startswith("payment_link."):
        entity: dict[str, Any] = payload.get("payment_link", {}).get("entity", {}) or {}
        ref = entity.get("id")
    elif event.startswith("payment."):
        entity = payload.get("payment", {}).get("entity", {}) or {}
        ref = entity.get("payment_link")
    else:
        raise ValidationError(
            f"Unsupported Razorpay event {event!r}.", details={"field": "event"}
        )
    amount = entity.get("amount")
    if not ref or amount is None:
        raise ValidationError(
            "Razorpay webhook entity is missing an id or amount.",
            details={"field": "entity"},
        )
    if event in ("payment_link.paid", "payment.captured"):
        status = "succeeded"
    elif event in ("payment_link.expired", "payment.failed"):
        status = "failed"
    else:
        raise ValidationError(
            f"Unsupported Razorpay event {event!r}.", details={"field": "event"}
        )
    return str(ref), int(amount), status
