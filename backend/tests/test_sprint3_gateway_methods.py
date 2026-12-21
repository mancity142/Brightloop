"""Sprint 3 adapter tests: saved-method charges and gateway refunds.

Covers the ``charge_saved_method`` and ``refund_payment`` contract on every
adapter (Mock, Razorpay, Stripe) with ``httpx.MockTransport`` - no network.
Idempotency headers, token-only payloads and decline mapping are asserted on
the exact request bytes.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from pytest import MonkeyPatch

from app.core.errors import GatewayError, ValidationError
from app.services.gateways import (
    RAZORPAY_API_BASE,
    STRIPE_API_BASE,
    MockGateway,
    RazorpayGateway,
    StripeGateway,
)


def _razorpay_settings(monkeypatch: MonkeyPatch, *, webhook: str = "rzp_wh") -> None:
    monkeypatch.setattr(
        "app.services.gateways.get_settings",
        lambda: SimpleNamespace(
            razorpay_webhook_secret=webhook,
            stripe_webhook_secret="stripe_wh",
        ),
    )


def _client(
    base_url: str,
    *,
    status: int = 200,
    body: Any = None,
    text: str | None = None,
    captured: dict[str, Any] | None = None,
) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured["method"] = request.method
            captured["url"] = str(request.url)
            captured["headers"] = dict(request.headers)
            captured["content"] = request.content
        if text is not None:
            return httpx.Response(status, text=text, request=request)
        return httpx.Response(status, json=body, request=request)

    return httpx.Client(base_url=base_url, transport=httpx.MockTransport(handler))


def _unreachable(base_url: str) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    return httpx.Client(base_url=base_url, transport=httpx.MockTransport(handler))


# --------------------------------------------------------------------------- #
# MockGateway: deterministic scripted declines and refunds
# --------------------------------------------------------------------------- #


def test_mock_gateway_saved_method_charge_outcomes() -> None:
    gateway = MockGateway()
    common = {"amount_minor": 10_000, "currency": "INR", "idempotency_key": "k1"}

    ok = gateway.charge_saved_method(payment_method_id="pm_ok", **common)
    assert ok.status == "succeeded"
    assert ok.decline_code is None
    assert ok.gateway_payment_id.startswith("mockcharge_")
    # Deterministic on token + idempotency key + amount + currency.
    again = gateway.charge_saved_method(payment_method_id="pm_ok", **common)
    assert again.gateway_payment_id == ok.gateway_payment_id

    soft = gateway.charge_saved_method(payment_method_id="pm_decline_soft", **common)
    assert soft.status == "failed"
    assert soft.decline_code == "insufficient_funds"

    hard = gateway.charge_saved_method(payment_method_id="pm_decline_hard", **common)
    assert hard.status == "failed"
    assert hard.decline_code == "do_not_honor"

    stolen = gateway.charge_saved_method(
        payment_method_id="pm_decline_noretry", **common
    )
    assert stolen.status == "failed"
    assert stolen.decline_code == "stolen_card"


def test_mock_gateway_refund_is_deterministic_and_keyed() -> None:
    gateway = MockGateway()
    first = gateway.refund_payment(
        gateway_payment_id="pay_1", amount_minor=500, idempotency_key="refund:CN-1"
    )
    replay = gateway.refund_payment(
        gateway_payment_id="pay_1", amount_minor=500, idempotency_key="refund:CN-1"
    )
    other = gateway.refund_payment(
        gateway_payment_id="pay_1", amount_minor=500, idempotency_key="refund:CN-2"
    )
    assert first.gateway_refund_id.startswith("mockrefund_")
    assert replay.gateway_refund_id == first.gateway_refund_id
    assert other.gateway_refund_id != first.gateway_refund_id


# --------------------------------------------------------------------------- #
# Razorpay adapter
# --------------------------------------------------------------------------- #


def test_razorpay_charge_saved_method_captured(
    monkeypatch: MonkeyPatch,
) -> None:
    _razorpay_settings(monkeypatch)
    captured: dict[str, Any] = {}
    client = _client(
        RAZORPAY_API_BASE,
        body={"id": "pay_rzp_1", "status": "captured"},
        captured=captured,
    )
    gateway = RazorpayGateway(key_id="rzp_key", key_secret="rzp_secret", http=client)
    result = gateway.charge_saved_method(
        amount_minor=99_900,
        currency="INR",
        payment_method_id="tok_abc",
        idempotency_key="inv_charge:inv-1:1",
        gateway_customer_id="cust_1",
    )

    assert result.status == "succeeded"
    assert result.gateway_payment_id == "pay_rzp_1"
    assert captured["url"].endswith("/payments")
    assert captured["headers"]["x-razorpay-idempotency-key"] == "inv_charge:inv-1:1"
    assert captured["headers"]["authorization"].startswith("Basic ")
    body = json.loads(captured["content"])
    assert body["amount"] == 99_900
    assert body["currency"] == "INR"
    assert body["card"] == {"token_id": "tok_abc"}
    assert body["customer_id"] == "cust_1"
    assert body["capture"] is True
    assert "card_number" not in body and "cvv" not in body


def test_razorpay_charge_saved_method_authorized_and_declines(
    monkeypatch: MonkeyPatch,
) -> None:
    _razorpay_settings(monkeypatch)
    authorized = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=_client(RAZORPAY_API_BASE, body={"id": "pay_2", "status": "authorized"}),
    ).charge_saved_method(
        amount_minor=100,
        currency="INR",
        payment_method_id="tok_ok",
        idempotency_key="k1",
    )
    assert authorized.status == "succeeded"

    failed = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=_client(
            RAZORPAY_API_BASE,
            body={
                "id": "pay_3",
                "status": "failed",
                "error_code": "BAD_REQUEST_ERROR",
                "error_description": "Card declined",
            },
        ),
    ).charge_saved_method(
        amount_minor=100,
        currency="INR",
        payment_method_id="tok_hard",
        idempotency_key="k2",
    )
    assert failed.status == "failed"
    assert failed.decline_code == "BAD_REQUEST_ERROR"
    assert failed.decline_message == "Card declined"

    pending = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=_client(
            RAZORPAY_API_BASE,
            body={"id": "pay_4", "status": "created", "error_reason": "bank_pending"},
        ),
    ).charge_saved_method(
        amount_minor=100,
        currency="INR",
        payment_method_id="tok_wait",
        idempotency_key="k3",
    )
    assert pending.status == "pending"
    assert pending.decline_code is None
    assert pending.decline_message == "bank_pending"


def test_razorpay_charge_saved_method_errors(
    monkeypatch: MonkeyPatch,
) -> None:
    _razorpay_settings(monkeypatch)
    with pytest.raises(ValidationError, match="not configured"):
        RazorpayGateway().charge_saved_method(
            amount_minor=1,
            currency="INR",
            payment_method_id="tok",
            idempotency_key="k",
        )

    _razorpay_settings(monkeypatch, webhook="")
    with pytest.raises(ValidationError, match="RAZORPAY_WEBHOOK_SECRET"):
        RazorpayGateway(key_id="k", key_secret="s").charge_saved_method(
            amount_minor=1,
            currency="INR",
            payment_method_id="tok",
            idempotency_key="k",
        )

    _razorpay_settings(monkeypatch)
    bad = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=_client(
            RAZORPAY_API_BASE,
            status=400,
            body={"error": {"description": "bad request"}},
        ),
    )
    with pytest.raises(GatewayError, match="bad request"):
        bad.charge_saved_method(
            amount_minor=1,
            currency="INR",
            payment_method_id="tok",
            idempotency_key="k",
        )

    non_json = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=_client(RAZORPAY_API_BASE, status=500, text="boom"),
    )
    with pytest.raises(GatewayError, match="boom"):
        non_json.charge_saved_method(
            amount_minor=1,
            currency="INR",
            payment_method_id="tok",
            idempotency_key="k",
        )

    no_id = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=_client(RAZORPAY_API_BASE, body={"status": "captured"}),
    )
    with pytest.raises(GatewayError, match="unexpected charge"):
        no_id.charge_saved_method(
            amount_minor=1,
            currency="INR",
            payment_method_id="tok",
            idempotency_key="k",
        )

    unreachable = RazorpayGateway(
        key_id="k", key_secret="s", http=_unreachable(RAZORPAY_API_BASE)
    )
    with pytest.raises(GatewayError, match="unreachable"):
        unreachable.charge_saved_method(
            amount_minor=1,
            currency="INR",
            payment_method_id="tok",
            idempotency_key="k",
        )


def test_razorpay_refund_processed_pending_and_errors(
    monkeypatch: MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    processed = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=_client(
            RAZORPAY_API_BASE,
            body={"id": "rfnd_1", "status": "processed"},
            captured=captured,
        ),
    ).refund_payment(gateway_payment_id="pay_1", amount_minor=500, idempotency_key="rk")
    assert processed.gateway_refund_id == "rfnd_1"
    assert processed.status == "succeeded"
    assert captured["url"].endswith("/payments/pay_1/refund")
    assert captured["headers"]["x-razorpay-idempotency-key"] == "rk"
    assert json.loads(captured["content"]) == {"amount": 500}

    pending = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=_client(RAZORPAY_API_BASE, body={"id": "rfnd_2", "status": "created"}),
    ).refund_payment(gateway_payment_id="pay_1", amount_minor=500, idempotency_key="rk")
    assert pending.status == "pending"

    with pytest.raises(ValidationError, match="not configured"):
        RazorpayGateway().refund_payment(
            gateway_payment_id="pay_1", amount_minor=500, idempotency_key="rk"
        )

    rejected = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=_client(
            RAZORPAY_API_BASE,
            status=400,
            body={"error": {"description": "refund rejected"}},
        ),
    )
    with pytest.raises(GatewayError, match="refund rejected"):
        rejected.refund_payment(
            gateway_payment_id="pay_1", amount_minor=500, idempotency_key="rk"
        )

    no_id = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=_client(RAZORPAY_API_BASE, body={"status": "processed"}),
    )
    with pytest.raises(GatewayError, match="unexpected refund"):
        no_id.refund_payment(
            gateway_payment_id="pay_1", amount_minor=500, idempotency_key="rk"
        )

    unreachable = RazorpayGateway(
        key_id="k", key_secret="s", http=_unreachable(RAZORPAY_API_BASE)
    )
    with pytest.raises(GatewayError, match="unreachable"):
        unreachable.refund_payment(
            gateway_payment_id="pay_1", amount_minor=500, idempotency_key="rk"
        )


# --------------------------------------------------------------------------- #
# Stripe adapter
# --------------------------------------------------------------------------- #


def _stripe_form(captured: dict[str, Any]) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(captured["content"].decode()).items()}


def test_stripe_charge_saved_method_succeeded() -> None:
    captured: dict[str, Any] = {}
    client = _client(
        STRIPE_API_BASE,
        body={"id": "pi_1", "status": "succeeded"},
        captured=captured,
    )
    gateway = StripeGateway(secret_key="sk_test", http=client)
    result = gateway.charge_saved_method(
        amount_minor=49_900,
        currency="USD",
        payment_method_id="pm_card_1",
        idempotency_key="inv_charge:inv-1:1",
        gateway_customer_id="cus_1",
    )

    assert result.status == "succeeded"
    assert result.gateway_payment_id == "pi_1"
    assert captured["url"].endswith("/payment_intents")
    assert captured["headers"]["idempotency-key"] == "inv_charge:inv-1:1"
    form = _stripe_form(captured)
    assert form["amount"] == "49900"
    assert form["currency"] == "usd"
    assert form["payment_method"] == "pm_card_1"
    assert form["confirm"] == "true"
    assert form["off_session"] == "true"
    assert form["customer"] == "cus_1"
    assert "card[number]" not in form and "cvv" not in captured["content"].decode()


def test_stripe_charge_saved_method_pending_and_failed() -> None:
    pending = StripeGateway(
        secret_key="sk",
        http=_client(STRIPE_API_BASE, body={"id": "pi_2", "status": "requires_action"}),
    ).charge_saved_method(
        amount_minor=100,
        currency="EUR",
        payment_method_id="pm_1",
        idempotency_key="k1",
    )
    assert pending.status == "pending"
    assert pending.gateway_payment_id == "pi_2"
    assert pending.decline_code is None

    failed = StripeGateway(
        secret_key="sk",
        http=_client(
            STRIPE_API_BASE,
            body={
                "id": "pi_3",
                "status": "requires_payment_method",
                "last_payment_error": {
                    "code": "card_declined",
                    "message": "Your card was declined.",
                },
            },
        ),
    ).charge_saved_method(
        amount_minor=100,
        currency="USD",
        payment_method_id="pm_2",
        idempotency_key="k2",
    )
    assert failed.status == "failed"
    assert failed.decline_code == "card_declined"
    assert failed.decline_message == "Your card was declined."

    failed_silent = StripeGateway(
        secret_key="sk",
        http=_client(STRIPE_API_BASE, body={"id": "pi_4", "status": "canceled"}),
    ).charge_saved_method(
        amount_minor=100,
        currency="USD",
        payment_method_id="pm_3",
        idempotency_key="k3",
    )
    assert failed_silent.status == "failed"
    assert failed_silent.decline_code is None
    assert failed_silent.decline_message is None


def test_stripe_charge_saved_method_errors() -> None:
    with pytest.raises(ValidationError, match="not configured"):
        StripeGateway().charge_saved_method(
            amount_minor=1,
            currency="USD",
            payment_method_id="pm_1",
            idempotency_key="k",
        )

    rejected = StripeGateway(
        secret_key="sk",
        http=_client(
            STRIPE_API_BASE,
            status=402,
            body={"error": {"message": "card declined by issuer"}},
        ),
    )
    with pytest.raises(GatewayError, match="card declined by issuer"):
        rejected.charge_saved_method(
            amount_minor=1,
            currency="USD",
            payment_method_id="pm_1",
            idempotency_key="k",
        )

    non_json = StripeGateway(
        secret_key="sk",
        http=_client(STRIPE_API_BASE, status=500, text="upstream exploded"),
    )
    with pytest.raises(GatewayError, match="upstream exploded"):
        non_json.charge_saved_method(
            amount_minor=1,
            currency="USD",
            payment_method_id="pm_1",
            idempotency_key="k",
        )

    no_id = StripeGateway(
        secret_key="sk",
        http=_client(STRIPE_API_BASE, body={"status": "succeeded"}),
    )
    with pytest.raises(GatewayError, match="unexpected charge"):
        no_id.charge_saved_method(
            amount_minor=1,
            currency="USD",
            payment_method_id="pm_1",
            idempotency_key="k",
        )

    unreachable = StripeGateway(secret_key="sk", http=_unreachable(STRIPE_API_BASE))
    with pytest.raises(GatewayError, match="unreachable"):
        unreachable.charge_saved_method(
            amount_minor=1,
            currency="USD",
            payment_method_id="pm_1",
            idempotency_key="k",
        )


def test_stripe_refund_succeeded_pending_and_errors() -> None:
    captured: dict[str, Any] = {}
    succeeded = StripeGateway(
        secret_key="sk",
        http=_client(
            STRIPE_API_BASE,
            body={"id": "re_1", "status": "succeeded"},
            captured=captured,
        ),
    ).refund_payment(
        gateway_payment_id="pi_1", amount_minor=12_345, idempotency_key="refund:CN-1"
    )
    assert succeeded.gateway_refund_id == "re_1"
    assert succeeded.status == "succeeded"
    assert captured["url"].endswith("/refunds")
    assert captured["headers"]["idempotency-key"] == "refund:CN-1"
    form = _stripe_form(captured)
    assert form == {"payment_intent": "pi_1", "amount": "12345"}

    pending = StripeGateway(
        secret_key="sk",
        http=_client(STRIPE_API_BASE, body={"id": "re_2", "status": "pending"}),
    ).refund_payment(
        gateway_payment_id="pi_1", amount_minor=100, idempotency_key="refund:CN-2"
    )
    assert pending.status == "pending"

    with pytest.raises(ValidationError, match="not configured"):
        StripeGateway().refund_payment(
            gateway_payment_id="pi_1", amount_minor=100, idempotency_key="k"
        )

    rejected = StripeGateway(
        secret_key="sk",
        http=_client(
            STRIPE_API_BASE,
            status=400,
            body={"error": {"message": "refund not allowed"}},
        ),
    )
    with pytest.raises(GatewayError, match="refund not allowed"):
        rejected.refund_payment(
            gateway_payment_id="pi_1", amount_minor=100, idempotency_key="k"
        )

    non_json = StripeGateway(
        secret_key="sk",
        http=_client(STRIPE_API_BASE, status=503, text="unavailable"),
    )
    with pytest.raises(GatewayError, match="unavailable"):
        non_json.refund_payment(
            gateway_payment_id="pi_1", amount_minor=100, idempotency_key="k"
        )

    no_id = StripeGateway(
        secret_key="sk",
        http=_client(STRIPE_API_BASE, body={"status": "succeeded"}),
    )
    with pytest.raises(GatewayError, match="unexpected refund"):
        no_id.refund_payment(
            gateway_payment_id="pi_1", amount_minor=100, idempotency_key="k"
        )

    unreachable = StripeGateway(secret_key="sk", http=_unreachable(STRIPE_API_BASE))
    with pytest.raises(GatewayError, match="unreachable"):
        unreachable.refund_payment(
            gateway_payment_id="pi_1", amount_minor=100, idempotency_key="k"
        )
