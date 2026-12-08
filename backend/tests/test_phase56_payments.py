"""Phase 56: stale Payment Link, retry and overpayment hardening."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from tests.test_payments import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    _invoice,
    _login,
    _seed_users,
    _send_webhook,
    _sign,
    _subscription,
)

pytestmark = pytest.mark.usefixtures("_seed_users")


def _checkout(client: TestClient, invoice_id: str, gateway: str = "mock") -> dict:
    _login(client, CUSTOMER)
    resp = client.post(
        f"/api/v1/invoices/{invoice_id}/pay", json={"gateway": gateway}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _chaos_webhook(client: TestClient, payload: dict, *, forged: bool = False):
    import json

    timestamp = str(int(time.time()))
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return client.post(
        "/webhooks/chaos",
        content=raw,
        headers={
            "X-Signature": (
                "00" * 32 if forged else _sign(payload, timestamp)
            ),
            "X-Webhook-Timestamp": timestamp,
        },
    )


def test_failed_then_succeeded_same_link_is_applied(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    ref = checkout["payment"]["gateway_payment_id"]

    failed = _send_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "failed",
        },
    )
    assert failed.status_code == 200
    assert failed.json()["status"] == "failed"

    # A declined first attempt must not poison the link: the retry succeeds.
    retried = _send_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "succeeded",
        },
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "succeeded"

    paid = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert paid["status"] == "paid"
    assert paid["amount_paid_minor"] == invoice["total_minor"]


def test_late_link_success_after_invoice_paid_is_recorded_unapplied(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    ref = checkout["payment"]["gateway_payment_id"]

    # Staff settles the invoice by bank transfer before the link callback.
    _login(client, ADMIN)
    manual = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"], "note": "Bank transfer"},
    )
    assert manual.status_code == 201, manual.text

    late = _send_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "succeeded",
        },
    )
    assert late.status_code == 200, late.text
    assert late.json()["status"] == "unapplied"

    # The ledger is not double-credited.
    current = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert current["status"] == "paid"
    assert current["amount_paid_minor"] == invoice["total_minor"]

    payments = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    statuses = sorted(p["status"] for p in payments)
    assert statuses == ["succeeded", "unapplied"]


def test_gateway_overpayment_credits_up_to_total_and_notes_excess(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    ref = checkout["payment"]["gateway_payment_id"]

    _login(client, ADMIN)
    partial = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": 100_00, "note": "Partial transfer"},
    )
    assert partial.status_code == 201

    # The link was created for the full total; its capture exceeds the
    # remaining balance. The excess is recorded, not credited twice.
    resp = _send_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "succeeded",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "succeeded"
    assert "overpayment_minor=10000" in resp.json()["note"]

    current = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert current["amount_paid_minor"] == invoice["total_minor"]


def test_duplicate_success_is_idempotent(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    payload = {
        "gateway_payment_id": checkout["payment"]["gateway_payment_id"],
        "amount_minor": invoice["total_minor"],
        "status": "succeeded",
    }
    assert _send_webhook(client, payload).json()["status"] == "succeeded"
    replay = _send_webhook(client, payload)
    assert replay.status_code == 200
    assert replay.json()["status"] == "succeeded"
    current = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert current["amount_paid_minor"] == invoice["total_minor"]


def test_chaos_gateway_failure_then_success(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"], gateway="chaos")
    assert checkout["payment"]["gateway"] == "chaos"
    ref = checkout["payment"]["gateway_payment_id"]
    assert ref.startswith("chaospay_")

    failed = _chaos_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "failed",
        },
    )
    assert failed.status_code == 200
    assert failed.json()["status"] == "failed"

    succeeded = _chaos_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "succeeded",
        },
    )
    assert succeeded.status_code == 200
    assert succeeded.json()["status"] == "succeeded"
    assert client.get(f"/api/v1/invoices/{invoice['id']}").json()["status"] == "paid"

    forged = _chaos_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "succeeded",
        },
        forged=True,
    )
    assert forged.status_code == 400


def test_late_link_success_after_invoice_void_is_unapplied(
    client: TestClient,
) -> None:
    """A link captured after staff voided the invoice is real money, but it
    must never be credited to a void document."""
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    ref = checkout["payment"]["gateway_payment_id"]

    _login(client, ADMIN)
    voided = client.post(f"/api/v1/invoices/{invoice['id']}/void")
    assert voided.status_code == 200, voided.text
    assert voided.json()["status"] == "void"

    late = _send_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "succeeded",
        },
    )
    assert late.status_code == 200, late.text
    assert late.json()["status"] == "unapplied"

    current = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert current["status"] == "void"
    assert current["amount_paid_minor"] == 0


def test_out_of_order_stale_failure_after_success_is_ignored(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    ref = checkout["payment"]["gateway_payment_id"]

    success = _send_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "succeeded",
        },
    )
    assert success.status_code == 200
    assert success.json()["status"] == "succeeded"

    # At-least-once delivery may replay an older failure after the success.
    stale = _send_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "failed",
        },
    )
    assert stale.status_code == 200
    assert stale.json()["status"] == "succeeded"

    current = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert current["status"] == "paid"
    assert current["amount_paid_minor"] == invoice["total_minor"]


def test_void_takes_a_row_lock_on_the_invoice(client: TestClient) -> None:
    """Regression: void must serialize with a concurrent payment.

    Without ``FOR UPDATE`` this method could read an open, unpaid invoice,
    lose the race to a payment, and then commit ``void`` with money credited.
    """
    from sqlalchemy import event

    from app.core.db import get_engine

    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, ADMIN)

    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        resp = client.post(f"/api/v1/invoices/{invoice['id']}/void")
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert resp.status_code == 200, resp.text
    assert any(
        "for update" in statement.lower() and "invoices" in statement.lower()
        for statement in statements
    )
