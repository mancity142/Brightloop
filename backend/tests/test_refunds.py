"""Phase 14 tests: refunds (staff-recorded, FIFO allocation, DECISIONS-028).

Builds on the payment test pattern: manual payments make the invoice paid,
then refunds are recorded through the API and the invariants are asserted
through the API (never invented state).
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.user import User, UserRole
from app.services.ledger_invariants import check_ledger_invariants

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
    product = client.post("/api/v1/products", json={"name": "Refund Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Refund Pro", "interval_unit": "month"},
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
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": _customer_id(client),
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _invoice(client: TestClient, sub_id: str) -> dict:
    invoices = client.get("/api/v1/invoices", params={"subscription_id": sub_id}).json()
    assert len(invoices) == 1
    return invoices[0]


def _paid_invoice(client: TestClient, *, amount: int | None = None) -> dict:
    """Subscription + invoice paid in full (optionally split into payments)."""
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    total = invoice["total_minor"]
    parts = [amount] if amount is not None else [total]
    _login(client, STAFF)
    for part in parts:
        resp = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": part}
        )
        assert resp.status_code == 201, resp.text
    return client.get(f"/api/v1/invoices/{invoice['id']}").json()


def _refund(client: TestClient, invoice_id: str, payload: dict):
    return client.post(f"/api/v1/invoices/{invoice_id}/refunds", json=payload)


def _invariants() -> dict[str, int]:
    session = get_session_factory()()
    try:
        return check_ledger_invariants(session)
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Full and partial refunds
# --------------------------------------------------------------------------- #


def test_partial_refund_keeps_invoice_paid_and_payment_succeeded(client: TestClient) -> None:
    invoice = _paid_invoice(client)

    resp = _refund(
        client, invoice["id"], {"amount_minor": 10_000, "reason": "goodwill"}
    )
    assert resp.status_code == 201, resp.text
    refunds = resp.json()
    assert len(refunds) == 1
    assert refunds[0]["amount_minor"] == 10_000
    assert refunds[0]["currency"] == "INR"
    assert refunds[0]["number"].startswith("CN-")
    assert refunds[0]["reason"] == "goodwill"
    assert refunds[0]["gateway"] == "manual"

    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "paid"  # partial: stays paid, money tracked separately
    assert after["paid_at"] is not None

    payments = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    assert payments[0]["status"] == "succeeded"
    assert _invariants()["total"] == 0


def test_full_refund_reopens_invoice_and_marks_payment_refunded(client: TestClient) -> None:
    invoice = _paid_invoice(client)

    resp = _refund(client, invoice["id"], {"amount_minor": invoice["total_minor"]})
    assert resp.status_code == 201, resp.text

    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "open"
    assert after["paid_at"] is None
    assert after["amount_paid_minor"] == 0

    payments = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    assert payments[0]["status"] == "refunded"
    assert _invariants()["total"] == 0

    # The reopened invoice can be paid again (real second capture).
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"]},
    )
    assert resp.status_code == 201, resp.text
    repaid = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert repaid["status"] == "paid"


def test_refund_after_full_refund_and_repayment_uses_the_new_capture(
    client: TestClient,
) -> None:
    """Phase 76: the refund cap is captured money, not lifetime refunds.

    Previously a lifetime ``already_refunded + amount > total`` check blocked
    refunding a legitimate second payment after an earlier full refund.
    """
    invoice = _paid_invoice(client)
    total = invoice["total_minor"]
    assert _refund(client, invoice["id"], {"amount_minor": total}).status_code == 201

    # Re-pay the reopened debt with a fresh capture.
    _login(client, STAFF)
    repaid = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": total},
    )
    assert repaid.status_code == 201, repaid.text
    assert (
        client.get(f"/api/v1/invoices/{invoice['id']}").json()["status"] == "paid"
    )

    # A partial refund of the NEW capture must be allowed.
    partial = _refund(client, invoice["id"], {"amount_minor": 10_000})
    assert partial.status_code == 201, partial.text
    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "paid"
    assert _invariants()["total"] == 0

    # Refunding the remainder empties the capture: the invoice reopens.
    rest = _refund(client, invoice["id"], {"amount_minor": total - 10_000})
    assert rest.status_code == 201, rest.text
    reopened = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert reopened["status"] == "open"
    assert reopened["paid_at"] is None
    assert reopened["amount_paid_minor"] == 0
    assert _invariants()["total"] == 0


def test_full_refund_grants_a_fresh_due_date(client: TestClient) -> None:
    """A reopened (refunded) debt must not be instantly overdue.

    Before Phase 49 the original due date survived the refund, so the next
    billing cycle marked the subscription past_due and the same dunning run
    could walk the whole ladder and suspend a customer who had just paid.
    """
    invoice = _paid_invoice(client)
    resp = _refund(client, invoice["id"], {"amount_minor": invoice["total_minor"]})
    assert resp.status_code == 201, resp.text

    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "open"
    assert datetime.fromisoformat(after["due_date"]) > datetime.now(UTC)

    _login(client, ADMIN)
    client.post("/api/v1/admin/billing/run").raise_for_status()
    subscription = client.get(
        f"/api/v1/subscriptions/{invoice['subscription_id']}"
    ).json()
    assert subscription["status"] == "active"


def test_refund_allocates_fifo_across_split_payments(client: TestClient) -> None:
    # Paid with two payments: 50_000 + 49_900.
    invoice = _paid_invoice(client, amount=50_000)
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": 49_900}
    )
    assert resp.status_code == 201, resp.text

    # Refund 55_000: 50_000 from the first payment, 5_000 from the second.
    resp = _refund(client, invoice["id"], {"amount_minor": 55_000})
    assert resp.status_code == 201, resp.text
    allocations = resp.json()
    assert len(allocations) == 2
    assert allocations[0]["amount_minor"] == 50_000
    assert allocations[1]["amount_minor"] == 5_000
    assert allocations[0]["number"] != allocations[1]["number"]

    payments = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    by_amount = {p["amount_minor"]: p["status"] for p in payments}
    assert by_amount[50_000] == "refunded"
    assert by_amount[49_900] == "succeeded"

    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "paid"  # 44_900 still with the customer
    # Regression (§1.1): a split-payment partial refund must not trip
    # amount_paid_matches_payments or the new refund-status invariant.
    counts = _invariants()
    assert counts["amount_paid_matches_payments"] == 0
    assert counts["refund_status_consistency"] == 0
    assert counts["total"] == 0


def test_targeted_refund_against_specific_payment(client: TestClient) -> None:
    invoice = _paid_invoice(client, amount=50_000)
    payments = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    second = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": 49_900}
    ).json()

    resp = _refund(
        client,
        invoice["id"],
        {"amount_minor": 1_000, "payment_id": second["id"]},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()[0]["payment_id"] == second["id"]

    payments = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    assert payments[0]["status"] == "succeeded"


# --------------------------------------------------------------------------- #
# Rejections
# --------------------------------------------------------------------------- #


def test_over_refund_rejected_with_refundable_amount(client: TestClient) -> None:
    invoice = _paid_invoice(client)

    resp = _refund(client, invoice["id"], {"amount_minor": invoice["total_minor"] + 1})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "unprocessable"
    assert resp.json()["error"]["details"]["refundable_minor"] == invoice["total_minor"]

    # After a partial refund the room shrinks accordingly.
    _refund(client, invoice["id"], {"amount_minor": 10_000})
    resp = _refund(client, invoice["id"], {"amount_minor": invoice["total_minor"] - 9_000})
    assert resp.status_code == 422


def test_refund_on_open_invoice_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    resp = _refund(client, invoice["id"], {"amount_minor": 1_000})
    assert resp.status_code == 409
    assert "paid invoices" in resp.json()["error"]["message"]


def test_refund_on_void_invoice_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    resp = client.post(f"/api/v1/invoices/{invoice['id']}/void")
    assert resp.status_code == 200, resp.text
    resp = _refund(client, invoice["id"], {"amount_minor": 1_000})
    assert resp.status_code == 409


def test_zero_and_negative_refund_rejected(client: TestClient) -> None:
    invoice = _paid_invoice(client)
    for amount in (0, -5):
        resp = _refund(client, invoice["id"], {"amount_minor": amount})
        assert resp.status_code == 422


def test_targeted_refund_unknown_payment_404(client: TestClient) -> None:
    import uuid as uuid_mod

    invoice = _paid_invoice(client)
    resp = _refund(
        client,
        invoice["id"],
        {"amount_minor": 1_000, "payment_id": str(uuid_mod.uuid4())},
    )
    assert resp.status_code == 404


# --------------------------------------------------------------------------- #
# RBAC + listing
# --------------------------------------------------------------------------- #


def test_customer_cannot_record_refund_but_can_read_own(client: TestClient) -> None:
    invoice = _paid_invoice(client)

    _login(client, CUSTOMER)
    resp = _refund(client, invoice["id"], {"amount_minor": 1_000})
    assert resp.status_code == 403

    # Staff records one; the customer can then read it on their invoice.
    _login(client, STAFF)
    resp = _refund(client, invoice["id"], {"amount_minor": 1_000})
    assert resp.status_code == 201, resp.text

    _login(client, CUSTOMER)
    mine = client.get(f"/api/v1/invoices/{invoice['id']}/refunds")
    assert mine.status_code == 200
    assert len(mine.json()) == 1

    # Another customer's refund is invisible.
    other = _paid_invoice(client)
    _login(client, CUSTOMER)
    resp = client.get(f"/api/v1/refunds/{other['id']}")
    assert resp.status_code in (403, 404)


def test_refunds_listing_and_filters(client: TestClient) -> None:
    first = _paid_invoice(client)
    second = _paid_invoice(client)
    _refund(client, first["id"], {"amount_minor": 1_000})
    _refund(client, second["id"], {"amount_minor": 2_000})

    _login(client, STAFF)
    all_refunds = client.get("/api/v1/refunds").json()
    assert len(all_refunds) >= 2

    filtered = client.get(
        "/api/v1/refunds", params={"invoice_id": first["id"]}
    ).json()
    assert len(filtered) == 1
    assert filtered[0]["amount_minor"] == 1_000

    single = client.get(f"/api/v1/refunds/{filtered[0]['id']}")
    assert single.status_code == 200
    assert single.json()["invoice_id"] == first["id"]


def test_credit_note_numbers_are_sequential(client: TestClient) -> None:
    first = _paid_invoice(client)
    second = _paid_invoice(client)
    r1 = _refund(client, first["id"], {"amount_minor": 100}).json()[0]
    r2 = _refund(client, second["id"], {"amount_minor": 100}).json()[0]
    assert int(r1["number"].split("-")[1]) + 1 == int(r2["number"].split("-")[1])
