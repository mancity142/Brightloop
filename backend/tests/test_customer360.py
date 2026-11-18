"""Phase 46 tests: Customer 360 overview (read-only aggregation).

The overview must be exactly the sum of recorded rows: no estimates, no
forecasts. These tests assert the numbers a customer's billing history
actually produces.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
from app.core.money import round_half_up
from app.core.security import hash_password
from app.models.invoices import Invoice
from app.models.user import User, UserRole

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


def _user_id(client: TestClient, email: str) -> str:
    return next(
        user for user in client.get("/api/v1/admin/users", params={"limit": 100}).json()
        if user["email"] == email
    )["id"]


def _setup(client: TestClient) -> dict:
    """One active INR plan (999.00/month) with 18% GST and a subscription."""
    _login(client, ADMIN)
    tax = client.post("/api/v1/taxes", json={"name": "GST", "basis_points": 1800}).json()
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": "month", "interval_count": 1},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 999_00},
    ).json()
    customer_id = _user_id(client, CUSTOMER)
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": customer_id,
            "plan_id": plan["id"],
            "price_id": price["id"],
            "tax_rate_id": tax["id"],
        },
    )
    assert resp.status_code == 201, resp.text
    subscription = resp.json()
    invoices = client.get(
        "/api/v1/invoices", params={"subscription_id": subscription["id"]}
    ).json()
    assert len(invoices) == 1
    return {"customer_id": customer_id, "invoice": invoices[0]}


def _overview(client: TestClient, customer_id: str) -> dict:
    resp = client.get(f"/api/v1/admin/customers/{customer_id}/overview")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _amount(rows: list[dict], currency: str = "INR") -> int:
    return next((row["amount_minor"] for row in rows if row["currency"] == currency), 0)


def test_overview_sums_only_recorded_money(client: TestClient) -> None:
    setup = _setup(client)
    invoice = setup["invoice"]
    total = invoice["total_minor"]
    assert total == 999_00 + round_half_up(999_00, 1800)

    paid = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": total, "note": "bank transfer"},
    )
    assert paid.status_code == 201, paid.text
    refund = client.post(
        f"/api/v1/invoices/{invoice['id']}/refunds",
        json={"amount_minor": 100_00, "reason": "goodwill"},
    )
    assert refund.status_code == 201, refund.text

    overview = _overview(client, setup["customer_id"])

    assert overview["customer"]["email"] == CUSTOMER
    assert overview["customer"]["role"] == "customer"
    assert len(overview["subscriptions"]) == 1
    row = overview["subscriptions"][0]
    assert row["plan_name"] == "Pro"
    assert row["product_name"] == "Suite"
    assert row["status"] == "active"
    assert row["unit_amount_minor"] == 999_00

    assert [item["id"] for item in overview["invoices"]] == [invoice["id"]]
    assert len(overview["payments"]) == 1
    assert len(overview["refunds"]) == 1

    totals = overview["totals"]
    assert _amount(totals["paid"]) == total
    assert _amount(totals["refunded"]) == 100_00
    # The invoice is still (partially) paid, so nothing is open.
    assert totals["open_balance"] == []
    assert totals["overdue_invoices"] == 0
    assert totals["active_subscriptions"] == 1


def test_overview_reports_open_balance_and_overdue_invoices(
    client: TestClient,
) -> None:
    setup = _setup(client)
    invoice = setup["invoice"]

    # Nothing paid yet: the whole invoice is open, and it is not overdue
    # until its due date passes.
    overview = _overview(client, setup["customer_id"])
    assert _amount(overview["totals"]["open_balance"]) == invoice["total_minor"]
    assert overview["totals"]["overdue_invoices"] == 0
    assert overview["totals"]["paid"] == []
    assert overview["totals"]["refunded"] == []

    factory = get_session_factory()
    session = factory()
    try:
        db_invoice = session.get(Invoice, UUID(invoice["id"]))
        assert db_invoice is not None
        db_invoice.due_date = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()

    overview = _overview(client, setup["customer_id"])
    assert overview["totals"]["overdue_invoices"] == 1
    assert _amount(overview["totals"]["open_balance"]) == invoice["total_minor"]


def test_overview_rejects_unknown_ids_and_non_customer_accounts(
    client: TestClient,
) -> None:
    _setup(client)
    resp = client.get(
        "/api/v1/admin/customers/00000000-0000-0000-0000-000000000000/overview"
    )
    assert resp.status_code == 404

    admin_id = _user_id(client, ADMIN)
    resp = client.get(f"/api/v1/admin/customers/{admin_id}/overview")
    assert resp.status_code == 400
    assert "customer accounts" in resp.text


def test_overview_is_admin_only(client: TestClient) -> None:
    setup = _setup(client)

    _login(client, STAFF)
    assert (
        client.get(
            f"/api/v1/admin/customers/{setup['customer_id']}/overview"
        ).status_code
        == 403
    )

    # Customers cannot read the aggregate screen either - not even their
    # own, since it exposes staff-only financial detail.
    _login(client, CUSTOMER)
    assert (
        client.get(
            f"/api/v1/admin/customers/{setup['customer_id']}/overview"
        ).status_code
        == 403
    )
