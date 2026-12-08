"""Tests for the Razorpay adapter (DECISIONS-027).

Network behavior is asserted through ``httpx.MockTransport`` - the exact
request (URL, auth, JSON body) and the response parsing, with no live API
access. Webhook normalization and signature verification are tested against
crafted payloads.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.core.errors import GatewayError, ValidationError
from app.services.gateways import (
    RAZORPAY_API_BASE,
    RazorpayGateway,
    parse_razorpay_webhook,
    verify_razorpay_signature,
)


class _FakeInvoice:
    """Just what the adapter may touch: number, currency, id."""

    number = "INV-029001"
    currency = "INR"
    id = "00000000-0000-0000-0000-000000000001"


def _capture_transport(captured: dict[str, Any], response: httpx.Response) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content)
        return response

    return httpx.Client(
        base_url=RAZORPAY_API_BASE, transport=httpx.MockTransport(handler)
    )


def test_create_intent_posts_payment_link_and_parses_response() -> None:
    captured: dict[str, Any] = {}
    response = httpx.Response(
        200,
        json={"id": "plink_abc123", "short_url": "https://rzp.io/i/abc123"},
        request=httpx.Request("POST", "https://api.razorpay.com/v1/payment_links"),
    )
    gateway = RazorpayGateway(
        key_id="rzp_test_key",
        key_secret="rzp_secret",
        http=_capture_transport(captured, response),
    )
    intent = gateway.create_intent(_FakeInvoice(), amount_minor=99900)

    assert intent.gateway_payment_id == "plink_abc123"
    assert intent.checkout_url == "https://rzp.io/i/abc123"
    assert captured["method"] == "POST"
    assert captured["url"].endswith("/payment_links")
    assert captured["auth"] is not None
    body = captured["body"]
    assert body["amount"] == 99900  # integer minor units, never floats
    assert body["currency"] == "INR"
    assert body["reference_id"] == "INV-029001"
    assert body["accept_partial"] is False
    assert body["notify"] == {"sms": False, "email": False}
    assert body["reminder_enable"] is False


def test_create_intent_requires_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = RazorpayGateway(key_id="", key_secret="")
    with pytest.raises(ValidationError, match="not configured"):
        gateway.create_intent(_FakeInvoice(), amount_minor=99900)


def test_create_intent_requires_webhook_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    # get_settings() is lru_cached, so patch the symbol the adapter reads.
    monkeypatch.setattr(
        "app.services.gateways.get_settings",
        lambda: SimpleNamespace(razorpay_webhook_secret=""),
    )
    gateway = RazorpayGateway(
        key_id="k",
        key_secret="s",
        http=httpx.Client(
            base_url=RAZORPAY_API_BASE,
            transport=httpx.MockTransport(
                lambda request: httpx.Response(500, json={})
            ),
        ),
    )
    with pytest.raises(ValidationError, match="RAZORPAY_WEBHOOK_SECRET"):
        gateway.create_intent(_FakeInvoice(), amount_minor=99900)


def test_create_intent_maps_gateway_rejection_to_gateway_error() -> None:
    response = httpx.Response(
        400,
        json={"error": {"description": "bad amount"}},
        request=httpx.Request("POST", "https://api.razorpay.com/v1/payment_links"),
    )
    gateway = RazorpayGateway(
        key_id="k", key_secret="s", http=_capture_transport({}, response)
    )
    with pytest.raises(GatewayError, match="bad amount"):
        gateway.create_intent(_FakeInvoice(), amount_minor=99900)


def test_stripe_gateway_requires_configuration() -> None:
    from app.services.gateways import get_gateway

    # Honest error: the default adapter has no keys in tests, so checkout via
    # Stripe fails loudly instead of pretending to charge (DECISIONS-027).
    with pytest.raises(ValidationError, match="not configured"):
        get_gateway("stripe").create_intent(_FakeInvoice(), amount_minor=99900)


# -- Webhook signature + normalization ---------------------------------------


def _sign(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _patch_secret(monkeypatch: pytest.MonkeyPatch, secret: str) -> None:
    monkeypatch.setattr(
        "app.services.gateways.get_settings",
        lambda: SimpleNamespace(razorpay_webhook_secret=secret),
    )


def test_verify_razorpay_signature_accepts_and_rejects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_secret(monkeypatch, "rzp_wh_secret")
    body = b'{"event":"payment_link.paid"}'
    verify_razorpay_signature(body, _sign(body, "rzp_wh_secret"))
    with pytest.raises(ValidationError, match="Invalid webhook signature"):
        verify_razorpay_signature(body, _sign(body, "wrong"))


def test_verify_razorpay_signature_enforces_the_timestamp_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_secret(monkeypatch, "rzp_wh_secret")
    body = b'{"event":"payment_link.paid"}'
    signature = _sign(body, "rzp_wh_secret")
    now = 1_000_000.0
    clock = lambda: now  # noqa: E731 - tiny deterministic clock

    verify_razorpay_signature(
        body, signature, timestamp="1000000", tolerance_seconds=300, clock=clock
    )
    for stale in ("999000", "1001000"):  # too old / too far in the future
        with pytest.raises(ValidationError, match="tolerance"):
            verify_razorpay_signature(
                body, signature, timestamp=stale, tolerance_seconds=300, clock=clock
            )
    with pytest.raises(ValidationError, match="Malformed"):
        verify_razorpay_signature(
            body, signature, timestamp="not-a-time",
            tolerance_seconds=300, clock=clock,
        )


def test_verify_signature_without_secret_fails_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_secret(monkeypatch, "")
    with pytest.raises(ValidationError, match="not configured"):
        verify_razorpay_signature(b"{}", "00" * 32)


def test_parse_payment_link_paid() -> None:
    body = json.dumps(
        {
            "event": "payment_link.paid",
            "payload": {
                "payment_link": {
                    "entity": {"id": "plink_abc", "amount": 99900, "status": "paid"}
                }
            },
        }
    ).encode()
    assert parse_razorpay_webhook(body) == (
        "plink_abc",
        99900,
        "succeeded",
        None,
        None,
    )


def test_parse_payment_captured_via_link_reference() -> None:
    body = json.dumps(
        {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_1",
                        "payment_link": "plink_abc",
                        "amount": 99900,
                    }
                }
            },
        }
    ).encode()
    assert parse_razorpay_webhook(body) == (
        "plink_abc",
        99900,
        "succeeded",
        None,
        None,
    )


def test_parse_failed_and_expired_events() -> None:
    failed = json.dumps(
        {
            "event": "payment.failed",
            "payload": {
                "payment": {"entity": {"payment_link": "plink_abc", "amount": 1}}
            },
        }
    ).encode()
    assert parse_razorpay_webhook(failed) == (
        "plink_abc",
        1,
        "failed",
        None,
        None,
    )
    expired = json.dumps(
        {
            "event": "payment_link.expired",
            "payload": {
                "payment_link": {"entity": {"id": "plink_abc", "amount": 1}}
            },
        }
    ).encode()
    assert parse_razorpay_webhook(expired) == (
        "plink_abc",
        1,
        "failed",
        None,
        None,
    )


def test_parse_failed_event_keeps_the_decline_reason() -> None:
    body = json.dumps(
        {
            "event": "payment.failed",
            "payload": {
                "payment": {
                    "entity": {
                        "payment_link": "plink_abc",
                        "amount": 99900,
                        "error_code": "BAD_REQUEST_ERROR",
                        "error_reason": "payment_failed",
                        "error_description": "Insufficient funds in account",
                    }
                }
            },
        }
    ).encode()
    assert parse_razorpay_webhook(body) == (
        "plink_abc",
        99900,
        "failed",
        "BAD_REQUEST_ERROR",
        "Insufficient funds in account",
    )


def test_parse_rejects_unknown_events_and_malformed_bodies() -> None:
    with pytest.raises(ValidationError, match="Unsupported Razorpay event"):
        parse_razorpay_webhook(b'{"event":"refund.processed"}')
    with pytest.raises(ValidationError, match="Malformed"):
        parse_razorpay_webhook(b"not json")
    missing = json.dumps(
        {"event": "payment.captured", "payload": {"payment": {"entity": {}}}}
    ).encode()
    with pytest.raises(ValidationError, match="missing an id or amount"):
        parse_razorpay_webhook(missing)
