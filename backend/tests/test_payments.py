"""Phase 6 tests: payments - manual records, mock checkout, webhooks."""

from __future__ import annotations

import hashlib
import hmac
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.invoices import Invoice
from app.models.subscriptions import Subscription
from app.models.user import User, UserRole
from app.services.billing_engine import run_billing_cycle

ADMIN = "admin@example.com"
STAFF = "staff@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_users")


@pytest.fixture()
def _seed_users(client: TestClient) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        session.add_all(
            [
                User(email=ADMIN, password_hash=hash_password(PASSWORD),
                     full_name="Admin", role=UserRole.admin),
                User(email=STAFF, password_hash=hash_password(PASSWORD),
                     full_name="Staffer", role=UserRole.staff),
                User(email=CUSTOMER, password_hash=hash_password(PASSWORD),
                     full_name="Customer", role=UserRole.customer),
            ]
        )
        session.commit()
    finally:
        session.close()


def _login(client: TestClient, email: str) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200


def _catalog(client: TestClient) -> dict:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": "month"},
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
    """Active subscription for CUSTOMER with a single open invoice (999.00 INR)."""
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


def _sign(payload: dict, timestamp: str) -> str:
    raw = TestClientJSON(payload)
    signed = f"{timestamp}.".encode() + raw
    return hmac.new(
        get_settings().payment_webhook_secret.encode(), signed, hashlib.sha256
    ).hexdigest()


def TestClientJSON(payload: dict) -> bytes:
    import json

    return json.dumps(payload, separators=(",", ":")).encode()


def _send_webhook(
    client: TestClient,
    payload: dict,
    *,
    signature: str | None = None,
    timestamp: str | None = None,
):
    timestamp = timestamp or str(int(time.time()))
    return client.post(
        "/webhooks/mock",
        content=TestClientJSON(payload),
        headers={
            "X-Signature": (
                signature if signature is not None else _sign(payload, timestamp)
            ),
            "X-Webhook-Timestamp": timestamp,
        },
    )


# --------------------------------------------------------------------------- #
# Manual payments (staff)
# --------------------------------------------------------------------------- #


def test_partial_then_full_manual_payment_marks_invoice_paid(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    assert invoice["total_minor"] == 999_00

    _login(client, STAFF)
    first = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": 50_000, "note": "bank transfer ref #1"},
    )
    assert first.status_code == 201, first.text
    assert first.json()["status"] == "succeeded"
    assert first.json()["gateway"] == "manual"

    after_partial = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after_partial["amount_paid_minor"] == 50_000
    assert after_partial["status"] == "open"

    second = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": 49_900}
    )
    assert second.status_code == 201

    paid = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert paid["status"] == "paid"
    assert paid["amount_paid_minor"] == 999_00
    assert paid["paid_at"] is not None


def test_manual_payment_overpayment_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, STAFF)
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": 999_00 + 1},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["details"]["field"] == "amount_minor"


def test_manual_payment_on_closed_invoice_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, STAFF)
    assert client.post(f"/api/v1/invoices/{invoice['id']}/void").status_code == 200
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": 100}
    )
    assert resp.status_code == 409


def test_manual_payment_nonpositive_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, STAFF)
    assert client.post(
        f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": 0}
    ).status_code == 422
    assert client.post(
        f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": -5}
    ).status_code == 422


def test_customer_cannot_record_manual_payment(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, CUSTOMER)
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": 100}
    )
    assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# Mock checkout + signed webhooks
# --------------------------------------------------------------------------- #


def test_mock_checkout_creates_pending_payment(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, CUSTOMER)
    resp = client.post(f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["payment"]["status"] == "pending"
    assert body["payment"]["gateway"] == "mock"
    assert body["payment"]["gateway_payment_id"].startswith("mockpay_")
    assert body["payment"]["amount_minor"] == 999_00
    assert body["checkout_url"] is not None
    # Invoice untouched while pending.
    current = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert current["amount_paid_minor"] == 0


def test_checkout_uses_the_configured_default_gateway(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, CUSTOMER)
    # Omitting the gateway is what the frontend now does; in the test
    # environment GATEWAY_DEFAULT is the mock gateway.
    resp = client.post(f"/api/v1/invoices/{invoice['id']}/pay", json={})
    assert resp.status_code == 200, resp.text
    assert resp.json()["payment"]["gateway"] == "mock"


def test_webhook_completes_checkout_and_flips_past_due_to_active(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])

    # Make the invoice overdue, then run the cycle: subscription -> past_due.
    factory = get_session_factory()
    session = factory()
    try:
        inv = session.get(Invoice, UUID(invoice["id"]))
        inv.due_date = datetime.now(UTC) - timedelta(days=10)
        session.commit()
    finally:
        session.close()
    stats_session = factory()
    try:
        run_billing_cycle(stats_session)
        stats_session.commit()
    finally:
        stats_session.close()
    assert (
        client.get(f"/api/v1/subscriptions/{sub['id']}").json()["status"] == "past_due"
    )

    # Checkout then webhook success: invoice paid, subscription active again.
    _login(client, CUSTOMER)
    checkout = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"}
    ).json()
    webhook = _send_webhook(
        client,
        {
            "gateway_payment_id": checkout["payment"]["gateway_payment_id"],
            "amount_minor": 999_00,
            "status": "succeeded",
        },
    )
    assert webhook.status_code == 200, webhook.text
    assert webhook.json()["status"] == "succeeded"

    paid = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert paid["status"] == "paid"
    assert paid["amount_paid_minor"] == 999_00
    assert (
        client.get(f"/api/v1/subscriptions/{sub['id']}").json()["status"] == "active"
    )


def test_webhook_replay_is_idempotent(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, CUSTOMER)
    checkout = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"}
    ).json()
    payload = {
        "gateway_payment_id": checkout["payment"]["gateway_payment_id"],
        "amount_minor": 999_00,
        "status": "succeeded",
    }
    assert _send_webhook(client, payload).status_code == 200
    replay = _send_webhook(client, payload)
    assert replay.status_code == 200
    paid = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert paid["amount_paid_minor"] == 999_00  # applied exactly once
    # The unique DB index backstop: a second payment row cannot exist.
    payments = client.get("/api/v1/payments", params={"invoice_id": invoice["id"]}).json()
    assert len(payments) == 1


def test_webhook_invalid_signature_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, CUSTOMER)
    checkout = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"}
    ).json()
    payload = {
        "gateway_payment_id": checkout["payment"]["gateway_payment_id"],
        "amount_minor": 999_00,
    }
    resp = _send_webhook(client, payload, signature="deadbeef")
    assert resp.status_code == 400
    # Nothing applied.
    current = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert current["amount_paid_minor"] == 0


def test_webhook_missing_timestamp_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, CUSTOMER)
    checkout = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"}
    ).json()
    payload = {
        "gateway_payment_id": checkout["payment"]["gateway_payment_id"],
        "amount_minor": 999_00,
        "status": "succeeded",
    }
    timestamp = str(int(time.time()))
    resp = client.post(
        "/webhooks/mock",
        content=TestClientJSON(payload),
        headers={"X-Signature": _sign(payload, timestamp)},
    )
    assert resp.status_code == 400
    assert "X-Webhook-Timestamp" in resp.text
    # Nothing applied.
    current = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert current["amount_paid_minor"] == 0


def test_webhook_stale_timestamp_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, CUSTOMER)
    checkout = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"}
    ).json()
    payload = {
        "gateway_payment_id": checkout["payment"]["gateway_payment_id"],
        "amount_minor": 999_00,
        "status": "succeeded",
    }
    stale = str(int(time.time()) - 10_000)
    resp = _send_webhook(client, payload, timestamp=stale)
    assert resp.status_code == 400
    assert "tolerance" in resp.text.lower()
    current = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert current["amount_paid_minor"] == 0


def test_webhook_future_timestamp_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, CUSTOMER)
    checkout = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"}
    ).json()
    payload = {
        "gateway_payment_id": checkout["payment"]["gateway_payment_id"],
        "amount_minor": 999_00,
        "status": "succeeded",
    }
    future = str(int(time.time()) + 10_000)
    resp = _send_webhook(client, payload, timestamp=future)
    assert resp.status_code == 400


def test_webhook_amount_mismatch_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, CUSTOMER)
    checkout = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"}
    ).json()
    resp = _send_webhook(
        client,
        {
            "gateway_payment_id": checkout["payment"]["gateway_payment_id"],
            "amount_minor": 100,
        },
    )
    assert resp.status_code == 400


def test_webhook_unknown_payment_reference(client: TestClient) -> None:
    resp = _send_webhook(
        client,
        {"gateway_payment_id": "mockpay_nosuch", "amount_minor": 100},
    )
    assert resp.status_code == 404


def test_failed_webhook_marks_payment_failed(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, CUSTOMER)
    checkout = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"}
    ).json()
    resp = _send_webhook(
        client,
        {
            "gateway_payment_id": checkout["payment"]["gateway_payment_id"],
            "amount_minor": 999_00,
            "status": "failed",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "failed"
    current = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert current["status"] == "open"


def test_webhook_unknown_gateway_rejected(client: TestClient) -> None:
    payload = {"gateway_payment_id": "x", "amount_minor": 100}
    raw = TestClientJSON(payload)
    signature = hmac.new(
        get_settings().payment_webhook_secret.encode(), raw, hashlib.sha256
    ).hexdigest()
    resp = client.post(
        "/webhooks/paypal", content=raw, headers={"X-Signature": signature}
    )
    assert resp.status_code == 400


def test_webhook_manual_gateway_rejected(client: TestClient) -> None:
    payload = {"gateway_payment_id": "x", "amount_minor": 100}
    raw = TestClientJSON(payload)
    signature = hmac.new(
        get_settings().payment_webhook_secret.encode(), raw, hashlib.sha256
    ).hexdigest()
    resp = client.post("/webhooks/manual", content=raw, headers={"X-Signature": signature})
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Checkout authorization + unconfigured gateways
# --------------------------------------------------------------------------- #


def test_unconfigured_gateway_checkout_fails_loudly(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, ADMIN)
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "razorpay"}
    )
    assert resp.status_code == 400
    assert "not configured" in resp.json()["error"]["message"]


def test_customer_cannot_checkout_other_customers_invoice(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    # Register a second customer and try to pay CUSTOMER's invoice.
    _login(client, ADMIN)
    other = client.post(
        "/api/v1/admin/users",
        json={"email": "other@example.com", "password": PASSWORD,
              "full_name": "Other", "role": "customer"},
    )
    assert other.status_code in (200, 201), other.text
    _login(client, "other@example.com")
    resp = client.post(f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"})
    assert resp.status_code == 403


def test_customer_sees_only_own_payments(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, STAFF)
    assert client.post(
        f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": 10_000}
    ).status_code == 201

    _login(client, CUSTOMER)
    mine = client.get("/api/v1/payments").json()
    assert len(mine) == 1
    assert mine[0]["gateway"] == "manual"

    # Another customer sees nothing.
    _login(client, ADMIN)
    client.post(
        "/api/v1/admin/users",
        json={"email": "other@example.com", "password": PASSWORD,
              "full_name": "Other", "role": "customer"},
    )
    _login(client, "other@example.com")
    assert client.get("/api/v1/payments").json() == []


def test_full_payment_from_subscription_past_due_and_renewal_flow(
    client: TestClient,
) -> None:
    """End-to-end: due invoice paid manually before renewal; renewal invoices
    only after the period end is reached."""
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, ADMIN)
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": 999_00}
    )
    assert resp.status_code == 201

    factory = get_session_factory()
    session = factory()
    try:
        s = session.get(Subscription, UUID(sub["id"]))
        s.current_period_end = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()
    cycle_session = factory()
    try:
        run_billing_cycle(cycle_session)
        cycle_session.commit()
    finally:
        cycle_session.close()

    invoices = client.get("/api/v1/invoices", params={"subscription_id": sub["id"]}).json()
    assert len(invoices) == 2  # renewal invoice issued; paid invoice stays paid
    assert any(i["status"] == "paid" for i in invoices)
    assert any(i["status"] == "open" for i in invoices)
