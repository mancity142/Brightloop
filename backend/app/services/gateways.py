"""Payment gateway abstraction.

``mock`` is the deterministic dev/test gateway. ``razorpay`` and ``stripe``
are real adapters against their hosted Payment Links / Checkout (the gateway
calls back via signed webhooks). The adapters never silently pretend to
charge (DECISIONS-027).

Both real adapters talk HTTP through an injectable ``httpx.Client``
(default: a real client); tests inject ``httpx.MockTransport`` and assert on
the exact request bytes. No network access in unit tests.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import structlog

from app.core.config import get_settings
from app.core.errors import GatewayError, ValidationError
from app.models.invoices import Invoice

logger = structlog.get_logger(__name__)

RAZORPAY_API_BASE = "https://api.razorpay.com/v1"
RAZORPAY_TIMEOUT_SECONDS = 15.0

STRIPE_API_BASE = "https://api.stripe.com/v1"
STRIPE_TIMEOUT_SECONDS = 15.0
STRIPE_WEBHOOK_TOLERANCE_SECONDS = 300  # replay window for the signed timestamp

# Deterministic sandbox gateways. They are available in development/test only:
# a production checkout must reach a real, configured gateway (Phase 76).
SANDBOX_GATEWAY_NAMES = frozenset({"mock", "chaos"})


class PaymentIntent(Protocol):
    gateway_payment_id: str
    checkout_url: str | None


class MockPaymentIntent:
    def __init__(self, gateway_payment_id: str, checkout_url: str | None) -> None:
        self.gateway_payment_id = gateway_payment_id
        self.checkout_url = checkout_url


@dataclass(frozen=True)
class GatewayChargeResult:
    """The outcome of charging a saved method.

    ``status`` is ``succeeded``, ``failed`` or ``pending``. A pending charge is
    real but not yet final; the gateway's webhook (or a later poll) resolves
    it. Decline fields are preserved verbatim when the issuer refused.
    """

    gateway_payment_id: str
    status: str = "succeeded"
    decline_code: str | None = None
    decline_message: str | None = None


@dataclass(frozen=True)
class GatewayRefundResult:
    gateway_refund_id: str
    status: str = "succeeded"


class PaymentGateway(Protocol):
    name: str

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent: ...

    def charge_saved_method(
        self,
        *,
        amount_minor: int,
        currency: str,
        payment_method_id: str,
        idempotency_key: str,
        gateway_customer_id: str | None = None,
    ) -> GatewayChargeResult: ...

    def refund_payment(
        self,
        *,
        gateway_payment_id: str,
        amount_minor: int,
        idempotency_key: str,
    ) -> GatewayRefundResult: ...


def _mock_digest(*parts: object) -> str:
    material = "|".join(str(part) for part in parts).encode()
    return hashlib.sha256(material).hexdigest()[:24]


class MockGateway:
    """Deterministic test gateway: intents are created, captures arrive via
    the mock webhook (``POST /webhooks/mock``) or auto-succeed in tests.

    Saved-method charges are deterministic on the idempotency key. A method
    token may encode a scripted decline: ``pm_decline_soft`` fails with
    ``insufficient_funds`` (retryable) and ``pm_decline_hard`` /
    ``pm_decline_noretry`` fail with a hard / do-not-retry code. This keeps
    dunning tests honest without a network or a real card.
    """

    name = "mock"

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent:
        from secrets import token_hex

        return MockPaymentIntent(
            gateway_payment_id=f"mockpay_{token_hex(12)}",
            checkout_url=f"/mock-checkout/{invoice.number}",
        )

    def charge_saved_method(
        self,
        *,
        amount_minor: int,
        currency: str,
        payment_method_id: str,
        idempotency_key: str,
        gateway_customer_id: str | None = None,
    ) -> GatewayChargeResult:
        digest = _mock_digest(
            payment_method_id, idempotency_key, amount_minor, currency
        )
        if payment_method_id.startswith("pm_decline_noretry"):
            return GatewayChargeResult(
                gateway_payment_id=f"mockcharge_{digest}",
                status="failed",
                decline_code="stolen_card",
                decline_message="The card was reported stolen.",
            )
        if payment_method_id.startswith("pm_decline_hard"):
            return GatewayChargeResult(
                gateway_payment_id=f"mockcharge_{digest}",
                status="failed",
                decline_code="do_not_honor",
                decline_message="The issuer declined the charge.",
            )
        if payment_method_id.startswith("pm_decline_soft"):
            return GatewayChargeResult(
                gateway_payment_id=f"mockcharge_{digest}",
                status="failed",
                decline_code="insufficient_funds",
                decline_message="Insufficient funds; try again later.",
            )
        return GatewayChargeResult(
            gateway_payment_id=f"mockcharge_{digest}", status="succeeded"
        )

    def refund_payment(
        self,
        *,
        gateway_payment_id: str,
        amount_minor: int,
        idempotency_key: str,
    ) -> GatewayRefundResult:
        return GatewayRefundResult(
            gateway_refund_id=(
                "mockrefund_"
                + _mock_digest(gateway_payment_id, amount_minor, idempotency_key)
            )
        )


class ChaosGateway(MockGateway):
    """Sandbox gateway for failure-mode exercises (Phase 56).

    It behaves exactly like ``mock`` for checkout creation, but lives under
    its own name so demo/test traffic cannot be confused with the ordinary
    mock gateway. Captures arrive as signed ``POST /webhooks/chaos`` calls;
    ``app.scripts.chaos_gateway`` drives failure/duplicate/stale sequences.
    """

    name = "chaos"

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent:
        from secrets import token_hex

        return MockPaymentIntent(
            gateway_payment_id=f"chaospay_{token_hex(12)}",
            checkout_url=f"/mock-checkout/{invoice.number}?gateway=chaos",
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

    def charge_saved_method(
        self,
        *,
        amount_minor: int,
        currency: str,
        payment_method_id: str,
        idempotency_key: str,
        gateway_customer_id: str | None = None,
    ) -> GatewayChargeResult:
        """Charge a Razorpay saved card/token.

        Razorpay's recurring flow supplies a token id from its client SDK; the
        adapter never sees a card number. ``X-Razorpay-Idempotency-Key`` makes
        a retried collection attempt safe.
        """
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
            "currency": currency,
            "method": "card",
            "card": {"token_id": payment_method_id},
            "capture": True,
        }
        if gateway_customer_id:
            payload["customer_id"] = gateway_customer_id
        try:
            resp = self._client().post(
                "/payments",
                json=payload,
                headers={
                    **self._auth_headers(),
                    "X-Razorpay-Idempotency-Key": idempotency_key,
                },
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"Razorpay API unreachable: {exc}") from exc
        if resp.status_code >= 400:
            detail = self._error_detail(resp)
            logger.warning("razorpay_charge_failed", status=resp.status_code)
            raise GatewayError(f"Razorpay rejected the charge request: {detail}")
        data = resp.json()
        payment_id = data.get("id")
        if not payment_id:
            raise GatewayError("Razorpay returned an unexpected charge response.")
        status = str(data.get("status") or "")
        if status in ("captured", "authorized"):
            return GatewayChargeResult(gateway_payment_id=str(payment_id))
        code = data.get("error_code")
        message = data.get("error_description") or data.get("error_reason")
        return GatewayChargeResult(
            gateway_payment_id=str(payment_id),
            status="failed" if status == "failed" else "pending",
            decline_code=str(code) if code else None,
            decline_message=str(message) if message else None,
        )

    def refund_payment(
        self,
        *,
        gateway_payment_id: str,
        amount_minor: int,
        idempotency_key: str,
    ) -> GatewayRefundResult:
        if not self._key_id or not self._key_secret:
            raise ValidationError(
                "Razorpay gateway is not configured (missing RAZORPAY_KEY_ID/SECRET)."
            )
        try:
            resp = self._client().post(
                f"/payments/{gateway_payment_id}/refund",
                json={"amount": amount_minor},
                headers={
                    **self._auth_headers(),
                    "X-Razorpay-Idempotency-Key": idempotency_key,
                },
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"Razorpay API unreachable: {exc}") from exc
        if resp.status_code >= 400:
            detail = self._error_detail(resp)
            logger.warning("razorpay_refund_failed", status=resp.status_code)
            raise GatewayError(f"Razorpay rejected the refund request: {detail}")
        data = resp.json()
        refund_id = data.get("id")
        if not refund_id:
            raise GatewayError("Razorpay returned an unexpected refund response.")
        return GatewayRefundResult(
            gateway_refund_id=str(refund_id),
            status="succeeded"
            if str(data.get("status") or "") == "processed"
            else "pending",
        )

    @staticmethod
    def _error_detail(resp: httpx.Response) -> str:
        try:
            err = resp.json().get("error", {})
            return str(err.get("description") or err.get("message") or resp.text[:200])
        except ValueError:
            return resp.text[:200]


class StripeGateway:
    """Real Stripe adapter via Payment Links (hosted Checkout page).

    ``create_intent`` creates a Stripe Payment Link for the invoice amount;
    the customer pays on Stripe's hosted Checkout, and Stripe calls
    ``POST /webhooks/stripe`` with a ``Stripe-Signature`` header
    (``t=<ts>,v1=<hex>,...``) verified with ``STRIPE_WEBHOOK_SECRET``.

    ``http`` is injectable for tests (``httpx.MockTransport``). When
    ``None`` a real client is created lazily.
    """

    name = "stripe"

    def __init__(self, secret_key: str = "", http: httpx.Client | None = None) -> None:
        self._secret_key = secret_key
        self._http = http

    def _client(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(
                base_url=STRIPE_API_BASE,
                timeout=STRIPE_TIMEOUT_SECONDS,
            )
        return self._http

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent:
        settings = get_settings()
        if not self._secret_key:
            raise ValidationError(
                "Stripe gateway is not configured (missing STRIPE_SECRET_KEY)."
            )
        if not settings.stripe_webhook_secret:
            raise ValidationError(
                "Stripe gateway requires STRIPE_WEBHOOK_SECRET so the payment "
                "callbacks can be authenticated."
            )
        # Stripe accepts form-encoded parameters (not JSON) and lowercase
        # currency codes. unit_amount is the integer minor-unit amount, the
        # same convention the rest of the app uses.
        payload: dict[str, Any] = {
            "line_items[0][quantity]": 1,
            "line_items[0][price_data][currency]": invoice.currency.lower(),
            "line_items[0][price_data][unit_amount]": amount_minor,
            "line_items[0][price_data][product_data][name]": f"Invoice {invoice.number}",
            "metadata[invoice_id]": str(invoice.id),
            "metadata[invoice_number]": invoice.number,
        }
        try:
            resp = self._client().post(
                "/payment_links", data=payload, auth=(self._secret_key, "")
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"Stripe API unreachable: {exc}") from exc
        if resp.status_code >= 400:
            detail = self._error_detail(resp)
            logger.warning("stripe_create_intent_failed", status=resp.status_code)
            raise GatewayError(f"Stripe rejected the payment link request: {detail}")
        data = resp.json()
        link_id = data.get("id")
        checkout_url = data.get("url")
        if not link_id or not checkout_url:
            raise GatewayError("Stripe returned an unexpected payment link response.")
        return MockPaymentIntent(gateway_payment_id=link_id, checkout_url=checkout_url)

    def charge_saved_method(
        self,
        *,
        amount_minor: int,
        currency: str,
        payment_method_id: str,
        idempotency_key: str,
        gateway_customer_id: str | None = None,
    ) -> GatewayChargeResult:
        """Create and confirm an off-session PaymentIntent on a saved method.

        The caller passes the tokenized ``pm_...`` id; no raw card data ever
        leaves the gateway's client-side flow. The idempotency key makes a
        retried collection attempt return the original intent instead of
        charging twice.
        """
        if not self._secret_key:
            raise ValidationError(
                "Stripe gateway is not configured (missing STRIPE_SECRET_KEY)."
            )
        payload: dict[str, Any] = {
            "amount": amount_minor,
            "currency": currency.lower(),
            "payment_method": payment_method_id,
            "confirm": "true",
            "off_session": "true",
        }
        if gateway_customer_id:
            payload["customer"] = gateway_customer_id
        try:
            resp = self._client().post(
                "/payment_intents",
                data=payload,
                auth=(self._secret_key, ""),
                headers={"Idempotency-Key": idempotency_key},
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"Stripe API unreachable: {exc}") from exc
        if resp.status_code >= 400:
            detail = self._error_detail(resp)
            logger.warning("stripe_charge_failed", status=resp.status_code)
            raise GatewayError(f"Stripe rejected the charge request: {detail}")
        data = resp.json()
        intent_id = data.get("id")
        if not intent_id:
            raise GatewayError("Stripe returned an unexpected charge response.")
        status = str(data.get("status") or "")
        if status == "succeeded":
            return GatewayChargeResult(gateway_payment_id=str(intent_id))
        if status in ("processing", "requires_action", "requires_confirmation"):
            return GatewayChargeResult(
                gateway_payment_id=str(intent_id), status="pending"
            )
        error = data.get("last_payment_error") or {}
        return GatewayChargeResult(
            gateway_payment_id=str(intent_id),
            status="failed",
            decline_code=str(error.get("code")) if error.get("code") else None,
            decline_message=(
                str(error.get("message")) if error.get("message") else None
            ),
        )

    def refund_payment(
        self,
        *,
        gateway_payment_id: str,
        amount_minor: int,
        idempotency_key: str,
    ) -> GatewayRefundResult:
        if not self._secret_key:
            raise ValidationError(
                "Stripe gateway is not configured (missing STRIPE_SECRET_KEY)."
            )
        try:
            resp = self._client().post(
                "/refunds",
                data={
                    "payment_intent": gateway_payment_id,
                    "amount": amount_minor,
                },
                auth=(self._secret_key, ""),
                headers={"Idempotency-Key": idempotency_key},
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"Stripe API unreachable: {exc}") from exc
        if resp.status_code >= 400:
            detail = self._error_detail(resp)
            logger.warning("stripe_refund_failed", status=resp.status_code)
            raise GatewayError(f"Stripe rejected the refund request: {detail}")
        data = resp.json()
        refund_id = data.get("id")
        if not refund_id:
            raise GatewayError("Stripe returned an unexpected refund response.")
        return GatewayRefundResult(
            gateway_refund_id=str(refund_id),
            status="succeeded"
            if str(data.get("status") or "") == "succeeded"
            else "pending",
        )

    @staticmethod
    def _error_detail(resp: httpx.Response) -> str:
        try:
            err = resp.json().get("error", {})
            return str(err.get("message") or resp.text[:200])
        except ValueError:
            return resp.text[:200]


_GATEWAYS: dict[str, PaymentGateway] = {
    "mock": MockGateway(),
    "chaos": ChaosGateway(),
    "razorpay": RazorpayGateway(
        key_id=get_settings().razorpay_key_id,
        key_secret=get_settings().razorpay_key_secret,
    ),
    "stripe": StripeGateway(secret_key=get_settings().stripe_secret_key),
}

MANUAL_GATEWAY = "manual"


def get_gateway(name: str) -> PaymentGateway:
    if name in SANDBOX_GATEWAY_NAMES and get_settings().app_env == "production":
        raise ValidationError(
            f"Gateway {name!r} is available only outside production; configure "
            "a real gateway for checkout.",
            details={"field": "gateway"},
        )
    gateway = _GATEWAYS.get(name)
    if gateway is None:
        raise ValidationError(
            f"Unknown gateway {name!r}.", details={"field": "gateway"}
        )
    return gateway


def verify_webhook_timestamp(
    timestamp: str | None,
    *,
    field: str,
    tolerance_seconds: int | None = None,
    clock: Callable[[], float] = time.time,
) -> None:
    """Reject a webhook delivery whose timestamp is stale or in the future.

    Razorpay and the generic gateway send a Unix-seconds timestamp header.
    The window is measured against the configured tolerance (default 300s).
    A missing header is tolerated by this helper for callers that do not use
    timestamps; the HTTP routes require it (Phase 76).
    """
    if timestamp is None:
        return
    try:
        value = int(timestamp)
    except (TypeError, ValueError):
        raise ValidationError(
            "Malformed webhook timestamp.",
            details={"field": field},
        ) from None
    tolerance = (
        tolerance_seconds
        if tolerance_seconds is not None
        else get_settings().webhook_timestamp_tolerance_seconds
    )
    if abs(clock() - value) > tolerance:
        raise ValidationError(
            "Webhook timestamp outside the tolerance window.",
            details={"field": field},
        )


def set_razorpay_gateway(gateway: RazorpayGateway) -> None:
    """Replace the Razorpay adapter (tests inject a mock-transport client)."""
    _GATEWAYS["razorpay"] = gateway


def set_stripe_gateway(gateway: StripeGateway) -> None:
    """Replace the Stripe adapter (tests inject a mock-transport client)."""
    _GATEWAYS["stripe"] = gateway


def verify_razorpay_signature(
    body: bytes,
    signature: str,
    *,
    timestamp: str | None = None,
    tolerance_seconds: int | None = None,
    clock: Callable[[], float] = time.time,
) -> None:
    """Authenticate a Razorpay webhook: HMAC-SHA256(raw body, webhook secret)
    in ``X-Razorpay-Signature`` (hex).

    Razorpay's signature covers the body only. Its ``X-Razorpay-Timestamp``
    header is checked against the replay window when supplied; the HTTP route
    requires it (Phase 76).
    """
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
    verify_webhook_timestamp(
        timestamp,
        field="X-Razorpay-Timestamp",
        tolerance_seconds=tolerance_seconds,
        clock=clock,
    )


def parse_razorpay_webhook(
    body: bytes,
) -> tuple[str, int, str, str | None, str | None]:
    """Normalize a Razorpay webhook for :meth:`PaymentService.process_webhook`.

    Returns ``(gateway_payment_id, amount_minor, status, decline_code,
    decline_message)``. The decline pair is populated only for
    ``payment.failed``, from the payment entity's ``error_code`` /
    ``error_reason`` and ``error_description``; it is ``None`` for an expired
    link, which is not a card decline.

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
    decline_code: str | None = None
    decline_message: str | None = None
    if event == "payment.failed":
        raw_code = entity.get("error_code") or entity.get("error_reason")
        raw_message = entity.get("error_description") or entity.get("error_reason")
        decline_code = str(raw_code) if raw_code else None
        decline_message = str(raw_message) if raw_message else None
    return str(ref), int(amount), status, decline_code, decline_message


def verify_stripe_signature(
    body: bytes,
    signature_header: str,
    *,
    tolerance_seconds: int = STRIPE_WEBHOOK_TOLERANCE_SECONDS,
    clock: Callable[[], float] = time.time,
) -> None:
    """Authenticate a Stripe webhook against its ``Stripe-Signature`` header.

    Header format: ``t=<unix-ts>,v1=<hex-hmac>[,v1=...]``. The signed payload
    is ``"<t>.<raw body>"``; the HMAC is SHA-256 keyed by
    ``STRIPE_WEBHOOK_SECRET``. The timestamp must be within
    ``tolerance_seconds`` of *now* (replay protection).
    """
    secret = get_settings().stripe_webhook_secret
    if not secret:
        raise ValidationError(
            "STRIPE_WEBHOOK_SECRET is not configured; cannot authenticate "
            "Stripe webhooks."
        )
    try:
        timestamp_s: str | None = None
        candidates: list[str] = []
        for part in signature_header.split(","):
            name, _, value = part.strip().partition("=")
            if name == "t" and timestamp_s is None:
                timestamp_s = value
            elif name == "v1":
                candidates.append(value)
    except ValueError:
        raise ValidationError(
            "Malformed Stripe-Signature header.",
            details={"field": "Stripe-Signature"},
        ) from None
    if not timestamp_s or not candidates:
        raise ValidationError(
            "Malformed Stripe-Signature header.",
            details={"field": "Stripe-Signature"},
        )
    try:
        timestamp = int(timestamp_s)
    except ValueError:
        raise ValidationError(
            "Malformed Stripe-Signature header.",
            details={"field": "Stripe-Signature"},
        ) from None
    signed_payload = f"{timestamp}.".encode() + body
    expected = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, candidate) for candidate in candidates):
        raise ValidationError(
            "Invalid webhook signature.", details={"field": "Stripe-Signature"}
        )
    if abs(clock() - timestamp) > tolerance_seconds:
        raise ValidationError(
            "Webhook signature timestamp outside the tolerance window.",
            details={"field": "Stripe-Signature"},
        )


def parse_stripe_webhook(
    body: bytes,
) -> tuple[str, int, str, str | None, str | None]:
    """Normalize a Stripe webhook for :meth:`PaymentService.process_webhook`.

    Returns ``(gateway_payment_id, amount_minor, status, decline_code,
    decline_message)``. The decline pair is read from ``failure_code`` /
    ``failure_message`` or a nested ``last_payment_error`` when the session
    provides one; an expired session carries no card-decline reason.

    Supported events (the ones a Payment Links integration produces):
    ``checkout.session.completed`` (ref = the session's ``payment_link`` id,
    the reference we stored at checkout) and ``checkout.session.expired``.
    No guessing: a completed session without a ``payment_link`` reference is
    rejected rather than matched by another field.
    """
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise ValidationError("Malformed webhook body.") from exc
    event = data.get("event", "")
    obj = data.get("data", {}).get("object", {}) or {}
    ref = obj.get("payment_link")
    amount = obj.get("amount_total")
    if not ref or amount is None:
        raise ValidationError(
            "Stripe webhook session is missing a payment_link reference or "
            "amount_total.",
            details={"field": "object"},
        )
    if event == "checkout.session.completed":
        status = "succeeded" if obj.get("payment_status", "paid") == "paid" else "failed"
    elif event == "checkout.session.expired":
        status = "failed"
    else:
        raise ValidationError(
            f"Unsupported Stripe event {event!r}.", details={"field": "event"}
        )
    decline_code: str | None = None
    decline_message: str | None = None
    if status == "failed":
        error = obj.get("last_payment_error") or {}
        raw_code = obj.get("failure_code") or error.get("code")
        raw_message = obj.get("failure_message") or error.get("message")
        decline_code = str(raw_code) if raw_code else None
        decline_message = str(raw_message) if raw_message else None
    return str(ref), int(amount), status, decline_code, decline_message
