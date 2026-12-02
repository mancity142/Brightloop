"""Unit tests: the Stripe adapter (Payment Links) + webhook auth/normalization.

httpx.MockTransport captures the exact request bytes; no network access.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from pytest import MonkeyPatch

from app.core.errors import GatewayError, ValidationError
from app.services.gateways import (
    StripeGateway,
    parse_stripe_webhook,
    set_stripe_gateway,
    verify_stripe_signature,
)

STRIPE_SECRET = "whsec_test_secret"


class _FakeInvoice:
    """Only the fields adapters use (mirrors the Razorpay tests)."""

    id = "inv-1"
    number = "INV-2026-0001"
    currency = "USD"


@pytest.fixture()
def _stripe_settings(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.gateways.get_settings",
        lambda: SimpleNamespace(stripe_webhook_secret=STRIPE_SECRET),
    )


def _capture_transport(
    handler: Any,
) -> tuple[httpx.Client, dict[str, Any]]:
    captured: dict[str, Any] = {}

    def wrapper(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["content"] = request.content
        captured["authorization"] = request.headers.get("Authorization")
        return handler(request)

    return httpx.Client(
        base_url="https://api.stripe.com/v1", transport=httpx.MockTransport(wrapper)
    ), captured


# -- create_intent ---------------------------------------------------------- #


def test_create_intent_posts_form_encoded_payment_link(_stripe_settings: None) -> None:
    client, captured = _capture_transport(
        lambda request: httpx.Response(
            200,
            json={"id": "plink_123", "url": "https://checkout.stripe.com/c/pay/x"},
            request=request,
        )
    )
    gateway = StripeGateway(secret_key="sk_test_key", http=client)
    intent = gateway.create_intent(_FakeInvoice(), amount_minor=499_00)

    assert intent.gateway_payment_id == "plink_123"
    assert intent.checkout_url == "https://checkout.stripe.com/c/pay/x"
    assert captured["method"] == "POST"
    assert captured["url"].endswith("/payment_links")
    # Stripe authenticates with the secret key as the basic-auth username.
    assert captured["authorization"] == "Basic c2tfdGVzdF9rZXk6"
    form = {k: v[0] for k, v in parse_qs(captured["content"].decode()).items()}
    assert form["line_items[0][quantity]"] == "1"
    assert form["line_items[0][price_data][currency]"] == "usd"
    assert form["line_items[0][price_data][unit_amount]"] == "49900"
    assert form["line_items[0][price_data][product_data][name]"] == "Invoice INV-2026-0001"
    assert form["metadata[invoice_id]"] == "inv-1"
    assert form["metadata[invoice_number]"] == "INV-2026-0001"


def test_missing_secret_key_is_rejected(_stripe_settings: None) -> None:
    gateway = StripeGateway(secret_key="")
    with pytest.raises(ValidationError, match="not configured"):
        gateway.create_intent(_FakeInvoice(), amount_minor=499_00)


def test_missing_webhook_secret_is_rejected(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.gateways.get_settings",
        lambda: SimpleNamespace(stripe_webhook_secret=""),
    )
    gateway = StripeGateway(secret_key="sk_test_key")
    with pytest.raises(ValidationError, match="STRIPE_WEBHOOK_SECRET"):
        gateway.create_intent(_FakeInvoice(), amount_minor=499_00)


def test_stripe_api_error_maps_to_gateway_error(_stripe_settings: None) -> None:
    client, _captured = _capture_transport(
        lambda request: httpx.Response(
            402, json={"error": {"message": "bad amount"}}, request=request
        )
    )
    gateway = StripeGateway(secret_key="sk_test_key", http=client)
    with pytest.raises(GatewayError, match="bad amount"):
        gateway.create_intent(_FakeInvoice(), amount_minor=499_00)


def test_stripe_unreachable_maps_to_gateway_error(_stripe_settings: None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    client = httpx.Client(
        base_url="https://api.stripe.com/v1", transport=httpx.MockTransport(handler)
    )
    gateway = StripeGateway(secret_key="sk_test_key", http=client)
    with pytest.raises(GatewayError, match="unreachable"):
        gateway.create_intent(_FakeInvoice(), amount_minor=499_00)


def test_stripe_unexpected_response_is_rejected(_stripe_settings: None) -> None:
    client, _captured = _capture_transport(
        lambda request: httpx.Response(200, json={"id": "plink_1"}, request=request)
    )
    gateway = StripeGateway(secret_key="sk_test_key", http=client)
    with pytest.raises(GatewayError, match="unexpected"):
        gateway.create_intent(_FakeInvoice(), amount_minor=499_00)


def test_set_stripe_gateway_swaps_the_registry(_stripe_settings: None) -> None:
    from app.services.gateways import get_gateway

    gateway = StripeGateway(secret_key="sk_test_key")
    set_stripe_gateway(gateway)
    assert get_gateway("stripe") is gateway
    set_stripe_gateway(StripeGateway(secret_key=""))  # restore unconfigured default


# -- Stripe-Signature verification ------------------------------------------ #


def _stripe_sign(body: bytes, ts: int, secret: str = STRIPE_SECRET) -> str:
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def test_valid_signature_is_accepted(_stripe_settings: None) -> None:
    body = json.dumps({"event": "checkout.session.completed"}).encode()
    ts = int(time.time())
    verify_stripe_signature(
        body, _stripe_sign(body, ts), clock=lambda: float(ts)
    )


def test_tampered_signature_is_rejected(_stripe_settings: None) -> None:
    body = json.dumps({"event": "checkout.session.completed"}).encode()
    ts = int(time.time())
    header = _stripe_sign(body, ts).replace("v1=", "v1=00")
    with pytest.raises(ValidationError, match="Invalid webhook signature"):
        verify_stripe_signature(body, header, clock=lambda: float(ts))


def test_body_swap_is_rejected(_stripe_settings: None) -> None:
    body = json.dumps({"event": "checkout.session.completed"}).encode()
    other = json.dumps({"event": "checkout.session.completed", "x": 1}).encode()
    ts = int(time.time())
    with pytest.raises(ValidationError, match="Invalid webhook signature"):
        verify_stripe_signature(other, _stripe_sign(body, ts), clock=lambda: float(ts))


def test_stale_timestamp_is_rejected(_stripe_settings: None) -> None:
    body = b"{}"
    ts = int(time.time()) - 301
    with pytest.raises(ValidationError, match="tolerance"):
        verify_stripe_signature(
            body, _stripe_sign(body, ts), clock=lambda: float(time.time())
        )


def test_malformed_header_is_rejected(_stripe_settings: None) -> None:
    body = b"{}"
    with pytest.raises(ValidationError, match="Malformed"):
        verify_stripe_signature(body, "not-a-signature", clock=time.time)
    with pytest.raises(ValidationError, match="Malformed"):
        verify_stripe_signature(body, "t=abc,v1=00", clock=time.time)


def test_missing_stripe_secret_is_rejected(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.gateways.get_settings",
        lambda: SimpleNamespace(stripe_webhook_secret=""),
    )
    with pytest.raises(ValidationError, match="STRIPE_WEBHOOK_SECRET"):
        verify_stripe_signature(b"{}", "t=1,v1=00", clock=time.time)


# -- Event normalization ----------------------------------------------------- #


def _session_body(event: str, **object_fields: Any) -> bytes:
    return json.dumps(
        {"id": "evt_1", "event": event, "data": {"object": object_fields}}
    ).encode()


def test_completed_paid_session_normalizes_to_succeeded() -> None:
    body = _session_body(
        "checkout.session.completed",
        payment_link="plink_123",
        amount_total=499_00,
        payment_status="paid",
    )
    assert parse_stripe_webhook(body) == (
        "plink_123",
        499_00,
        "succeeded",
        None,
        None,
    )


def test_completed_unpaid_session_normalizes_to_failed() -> None:
    body = _session_body(
        "checkout.session.completed",
        payment_link="plink_123",
        amount_total=499_00,
        payment_status="unpaid",
    )
    assert parse_stripe_webhook(body) == (
        "plink_123",
        499_00,
        "failed",
        None,
        None,
    )


def test_expired_session_normalizes_to_failed() -> None:
    body = _session_body(
        "checkout.session.expired", payment_link="plink_123", amount_total=499_00
    )
    assert parse_stripe_webhook(body) == (
        "plink_123",
        499_00,
        "failed",
        None,
        None,
    )


def test_failed_session_keeps_a_nested_decline_reason() -> None:
    body = _session_body(
        "checkout.session.completed",
        payment_link="plink_123",
        amount_total=499_00,
        payment_status="unpaid",
        last_payment_error={
            "code": "card_declined",
            "message": "Your card was declined.",
        },
    )
    assert parse_stripe_webhook(body) == (
        "plink_123",
        499_00,
        "failed",
        "card_declined",
        "Your card was declined.",
    )


def test_unsupported_event_is_rejected() -> None:
    body = _session_body(
        "invoice.paid", payment_link="plink_123", amount_total=499_00
    )
    with pytest.raises(ValidationError, match="Unsupported Stripe event"):
        parse_stripe_webhook(body)


def test_missing_reference_is_rejected_not_guessed() -> None:
    body = _session_body(
        "checkout.session.completed", id="cs_1", amount_total=499_00
    )
    with pytest.raises(ValidationError, match="payment_link"):
        parse_stripe_webhook(body)


def test_malformed_body_is_rejected() -> None:
    with pytest.raises(ValidationError, match="Malformed"):
        parse_stripe_webhook(b"not json")
