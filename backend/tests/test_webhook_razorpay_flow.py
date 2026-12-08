"""Integration test: Razorpay checkout -> signed Razorpay webhook -> paid.

Uses the real app + test database with a mock-transport Razorpay adapter;
the webhook is a real HTTP call with a real HMAC signature.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.user import User, UserRole
from app.services.gateways import RazorpayGateway, set_razorpay_gateway

ADMIN = "admin@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"
RZP_SECRET = "test-rzp-wh-secret"

pytestmark = pytest.mark.usefixtures("_seed_users")


@pytest.fixture()
def _seed_users(client: TestClient) -> None:
    """Same accounts the payment tests use (module-local in test_payments)."""
    factory = get_session_factory()
    session = factory()
    try:
        session.add_all(
            [
                User(email=ADMIN, password_hash=hash_password(PASSWORD),
                     full_name="Admin", role=UserRole.admin),
                User(email=CUSTOMER, password_hash=hash_password(PASSWORD),
                     full_name="Customer", role=UserRole.customer),
            ]
        )
        session.commit()
    finally:
        session.close()


@pytest.fixture()
def _rzp_adapter() -> None:
    """Razorpay adapter backed by a mock transport; restored afterwards."""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"id": "plink_test_1", "short_url": "https://rzp.io/i/t1"},
            request=request,
        )

    set_razorpay_gateway(
        RazorpayGateway(
            key_id="rzp_test_key",
            key_secret="rzp_secret",
            http=httpx.Client(
                base_url="https://api.razorpay.com/v1",
                transport=httpx.MockTransport(handler),
            ),
        )
    )
    yield captured
    # Restore a default-configured (unconfigured) adapter: no test state leak.
    set_razorpay_gateway(RazorpayGateway(key_id="k", key_secret="s"))


def _login(client: TestClient, email: str) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200


def _catalog(client: TestClient) -> dict:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "RZP Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "RZP Pro", "interval_unit": "month"},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 999_00},
    ).json()
    return {"plan_id": plan["id"], "price_id": price["id"]}


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _subscription(client: TestClient) -> dict:
    catalog = _catalog(client)
    body = {
        "customer_id": _customer_id(client),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
    }
    resp = client.post("/api/v1/subscriptions", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _invoice(client: TestClient, sub_id: str) -> dict:
    invoices = client.get("/api/v1/invoices", params={"subscription_id": sub_id}).json()
    assert len(invoices) == 1
    return invoices[0]


def _rzp_webhook(
    client: TestClient, *, ref: str, amount: int, event: str, secret: str
):
    body = json.dumps(
        {
            "event": event,
            "payload": {
                "payment_link": {"entity": {"id": ref, "amount": amount}}
            },
        }
    ).encode()
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        "/webhooks/razorpay",
        content=body,
        headers={
            "X-Razorpay-Signature": sig,
            "X-Razorpay-Timestamp": str(int(time.time())),
        },
    )


def _razorpay_body() -> bytes:
    return json.dumps(
        {
            "event": "payment_link.paid",
            "payload": {
                "payment_link": {
                    "entity": {"id": "plink_test_1", "amount": 999_00}
                }
            },
        }
    ).encode()


def test_razorpay_webhook_requires_a_timestamp_header(client: TestClient) -> None:
    body = _razorpay_body()
    sig = hmac.new(RZP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    resp = client.post(
        "/webhooks/razorpay",
        content=body,
        headers={"X-Razorpay-Signature": sig},
    )
    assert resp.status_code == 400
    assert "X-Razorpay-Timestamp" in resp.text


def test_razorpay_webhook_rejects_a_stale_timestamp(client: TestClient) -> None:
    body = _razorpay_body()
    sig = hmac.new(RZP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    stale = str(int(time.time()) - 10_000)
    resp = client.post(
        "/webhooks/razorpay",
        content=body,
        headers={
            "X-Razorpay-Signature": sig,
            "X-Razorpay-Timestamp": stale,
        },
    )
    assert resp.status_code == 400
    assert "tolerance" in resp.text.lower()


def test_razorpay_checkout_and_webhook_pay_invoice(
    client: TestClient, _rzp_adapter: dict[str, Any]
) -> None:
    _ = _rzp_adapter
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    assert invoice["total_minor"] == 999_00

    # Checkout through the razorpay gateway (mock transport serves the API).
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "razorpay"}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["payment"]["gateway"] == "razorpay"
    assert data["payment"]["gateway_payment_id"] == "plink_test_1"
    assert data["checkout_url"] == "https://rzp.io/i/t1"
    assert _rzp_adapter["body"]["amount"] == 999_00
    assert _rzp_adapter["body"]["currency"] == "INR"
    assert _rzp_adapter["body"]["reference_id"] == invoice["number"]

    # The gateway calls back with a signed webhook (payment_link.paid).
    resp = _rzp_webhook(
        client, ref="plink_test_1", amount=999_00, event="payment_link.paid", secret=RZP_SECRET
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "succeeded"

    paid = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert paid["status"] == "paid"

    # Replay after success is idempotent.
    resp = _rzp_webhook(
        client, ref="plink_test_1", amount=999_00, event="payment_link.paid", secret=RZP_SECRET
    )
    assert resp.status_code == 200, resp.text

    # A bad signature is rejected even for a known reference.
    body = json.dumps(
        {
            "event": "payment_link.paid",
            "payload": {"payment_link": {"entity": {"id": "plink_test_1", "amount": 999_00}}},
        }
    ).encode()
    resp = client.post(
        "/webhooks/razorpay",
        content=body,
        headers={
            "X-Razorpay-Signature": "00" * 32,
            "X-Razorpay-Timestamp": str(int(time.time())),
        },
    )
    assert resp.status_code == 400
