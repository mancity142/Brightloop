"""Integration test: Stripe checkout -> signed Stripe webhook -> paid.

Uses the real app + test database with a mock-transport Stripe adapter; the
webhook is a real HTTP call with a real ``Stripe-Signature`` header.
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
from app.services.gateways import StripeGateway, set_stripe_gateway

ADMIN = "admin@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"
STRIPE_SECRET = "test-stripe-wh-secret"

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
def _stripe_adapter() -> dict[str, Any]:
    """Stripe adapter backed by a mock transport; restored afterwards."""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["content"] = request.content
        return httpx.Response(
            200,
            json={
                "id": "plink_test_1",
                "url": "https://checkout.stripe.com/c/pay/t1",
            },
            request=request,
        )

    set_stripe_gateway(
        StripeGateway(
            secret_key="sk_test_key",
            http=httpx.Client(
                base_url="https://api.stripe.com/v1",
                transport=httpx.MockTransport(handler),
            ),
        )
    )
    yield captured
    # Restore a default-configured (unconfigured) adapter: no test state leak.
    set_stripe_gateway(StripeGateway(secret_key=""))


def _login(client: TestClient, email: str) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200


def _catalog(client: TestClient) -> dict:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Stripe Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Stripe Pro", "interval_unit": "month"},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "USD", "unit_amount_minor": 199_00},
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


def _stripe_webhook(
    client: TestClient,
    *,
    ref: str,
    amount: int,
    event: str = "checkout.session.completed",
    secret: str = STRIPE_SECRET,
    ts: int | None = None,
):
    body = json.dumps(
        {
            "id": "evt_1",
            "event": event,
            "data": {
                "object": {
                    "object": "checkout.session",
                    "payment_link": ref,
                    "amount_total": amount,
                    "payment_status": "paid",
                }
            },
        }
    ).encode()
    timestamp = ts if ts is not None else int(time.time())
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return client.post(
        "/webhooks/stripe",
        content=body,
        headers={"Stripe-Signature": f"t={timestamp},v1={mac}"},
    )


def test_stripe_checkout_and_webhook_pay_invoice(
    client: TestClient, _stripe_adapter: dict[str, Any]
) -> None:
    _ = _stripe_adapter
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    assert invoice["total_minor"] == 199_00

    # Checkout through the stripe gateway (mock transport serves the API).
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "stripe"}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["payment"]["gateway"] == "stripe"
    assert data["payment"]["gateway_payment_id"] == "plink_test_1"
    assert data["checkout_url"] == "https://checkout.stripe.com/c/pay/t1"

    from urllib.parse import parse_qs

    form = {k: v[0] for k, v in parse_qs(_stripe_adapter["content"].decode()).items()}
    assert form["line_items[0][price_data][unit_amount]"] == "19900"
    assert form["line_items[0][price_data][currency]"] == "usd"
    assert form["metadata[invoice_number]"] == invoice["number"]

    # The gateway calls back with a signed webhook (checkout.session.completed).
    resp = _stripe_webhook(client, ref="plink_test_1", amount=199_00)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "succeeded"

    paid = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert paid["status"] == "paid"

    # Replay after success is idempotent.
    resp = _stripe_webhook(client, ref="plink_test_1", amount=199_00)
    assert resp.status_code == 200, resp.text

    # A bad signature is rejected even for a known reference.
    body = json.dumps(
        {
            "id": "evt_2",
            "event": "checkout.session.completed",
            "data": {
                "object": {
                    "payment_link": "plink_test_1",
                    "amount_total": 199_00,
                    "payment_status": "paid",
                }
            },
        }
    ).encode()
    resp = client.post(
        "/webhooks/stripe",
        content=body,
        headers={"Stripe-Signature": f"t={int(time.time())},v1={'00' * 32}"},
    )
    assert resp.status_code == 400


def test_stripe_expired_session_fails_payment(
    client: TestClient, _stripe_adapter: dict[str, Any]
) -> None:
    _ = _stripe_adapter
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "stripe"}
    )
    assert resp.status_code == 200, resp.text

    resp = _stripe_webhook(
        client, ref="plink_test_1", amount=199_00, event="checkout.session.expired"
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "failed"
