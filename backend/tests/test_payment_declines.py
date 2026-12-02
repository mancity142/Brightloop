"""Phase 65: decline reasons survive the webhook and stay faithful history."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.metrics import render_domain_counters, reset_metrics
from tests.test_payments import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    _invoice,
    _login,
    _seed_users,
    _send_webhook,
    _subscription,
)

pytestmark = pytest.mark.usefixtures("_seed_users")


def _checkout(client: TestClient, invoice_id: str) -> dict:
    _login(client, CUSTOMER)
    response = client.post(
        f"/api/v1/invoices/{invoice_id}/pay", json={"gateway": "mock"}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _fail(
    client: TestClient,
    ref: str,
    amount_minor: int,
    *,
    code: str | None = None,
    message: str | None = None,
):
    payload: dict[str, object] = {
        "gateway_payment_id": ref,
        "amount_minor": amount_minor,
        "status": "failed",
    }
    if code is not None:
        payload["decline_code"] = code
    if message is not None:
        payload["decline_message"] = message
    return _send_webhook(client, payload)


def _payment(client: TestClient, payment_id: str) -> dict:
    _login(client, CUSTOMER)
    response = client.get(f"/api/v1/payments/{payment_id}")
    assert response.status_code == 200, response.text
    return response.json()


def test_decline_code_is_persisted_and_classified(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    payment_id = checkout["payment"]["id"]

    failed = _fail(
        client,
        checkout["payment"]["gateway_payment_id"],
        invoice["total_minor"],
        code="insufficient_funds",
        message="Insufficient funds in the account.",
    )
    assert failed.status_code == 200, failed.text

    stored = _payment(client, payment_id)
    assert stored["status"] == "failed"
    assert stored["decline_code"] == "insufficient_funds"
    assert stored["decline_class"] == "soft"
    assert "Insufficient funds" in stored["decline_message"]


def test_unknown_code_is_classified_hard_not_retryable(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])

    _fail(
        client,
        checkout["payment"]["gateway_payment_id"],
        invoice["total_minor"],
        code="brand_new_gateway_reason",
    )
    stored = _payment(client, checkout["payment"]["id"])
    assert stored["decline_class"] == "hard"


def test_expired_link_is_failed_without_a_fake_decline(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])

    _fail(client, checkout["payment"]["gateway_payment_id"], invoice["total_minor"])
    stored = _payment(client, checkout["payment"]["id"])
    assert stored["status"] == "failed"
    # An expired link is not a card decline: no class is invented.
    assert stored["decline_code"] is None
    assert stored["decline_class"] is None


def test_duplicate_failure_keeps_the_first_reason(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    ref = checkout["payment"]["gateway_payment_id"]

    first = _fail(
        client, ref, invoice["total_minor"], code="insufficient_funds"
    )
    assert first.status_code == 200
    second = _fail(client, ref, invoice["total_minor"], code="stolen_card")
    assert second.status_code == 200

    stored = _payment(client, checkout["payment"]["id"])
    assert stored["decline_code"] == "insufficient_funds"
    assert stored["decline_class"] == "soft"


def test_a_later_failure_fills_a_missing_reason(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    ref = checkout["payment"]["gateway_payment_id"]

    assert _fail(client, ref, invoice["total_minor"]).status_code == 200
    assert (
        _fail(
            client, ref, invoice["total_minor"], code="card_declined"
        ).status_code
        == 200
    )

    stored = _payment(client, checkout["payment"]["id"])
    assert stored["decline_code"] == "card_declined"
    assert stored["decline_class"] == "hard"


def test_success_after_a_decline_keeps_the_decline_history(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    ref = checkout["payment"]["gateway_payment_id"]

    _fail(
        client, ref, invoice["total_minor"], code="insufficient_funds"
    )
    succeeded = _send_webhook(
        client,
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "succeeded",
        },
    )
    assert succeeded.status_code == 200, succeeded.text

    stored = _payment(client, checkout["payment"]["id"])
    assert stored["status"] == "succeeded"
    # The decline is why recovery was possible; erasing it would erase the
    # evidence used to measure the policy.
    assert stored["decline_code"] == "insufficient_funds"
    assert stored["decline_class"] == "soft"


def test_manual_payments_have_no_decline_fields(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, ADMIN)
    created = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"], "note": "bank transfer"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["decline_code"] is None
    assert body["decline_class"] is None
    assert body["decline_message"] is None


def test_decline_counter_is_exposed(client: TestClient) -> None:
    reset_metrics()
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    checkout = _checkout(client, invoice["id"])
    _fail(
        client,
        checkout["payment"]["gateway_payment_id"],
        invoice["total_minor"],
        code="insufficient_funds",
    )

    text = render_domain_counters()
    assert (
        'bl_payment_declines_total{code="insufficient_funds",'
        'decline_class="soft",gateway="mock"} 1'
    ) in text
