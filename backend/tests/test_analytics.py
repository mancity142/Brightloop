"""Phase 8 tests: analytics snapshot (MRR, revenue, receivables)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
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


def _catalog(client: TestClient, *, unit: str = "month", amount: int = 999_00) -> dict:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": unit, "interval_count": 1},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": amount},
    ).json()
    return {"plan_id": plan["id"], "price_id": price["id"]}


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _subscription(client: TestClient, catalog: dict, *, quantity: int = 1) -> dict:
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": _customer_id(client),
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "quantity": quantity,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _snapshot(client: TestClient) -> dict:
    resp = client.get("/api/v1/admin/analytics")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_empty_snapshot_shape(client: TestClient) -> None:
    _login(client, ADMIN)
    snap = _snapshot(client)
    assert snap["subscription_counts"] == {}
    assert snap["mrr_by_currency"] == []
    assert snap["revenue_this_month_by_currency"] == []
    assert snap["open_receivables_by_currency"] == []
    assert snap["overdue_invoices"] == 0
    assert "as_of" in snap


def test_mrr_counts_active_and_past_due_by_currency(client: TestClient) -> None:
    catalog = _catalog(client)
    sub = _subscription(client, catalog, quantity=2)  # active: 2 x 99900
    # Flip the invoice overdue and run the cycle -> past_due subscription.
    factory = get_session_factory()
    session = factory()
    try:
        inv = (
            session.query(Invoice)
            .filter(Invoice.subscription_id == UUID(sub["id"]))
            .one()
        )
        inv.due_date = datetime.now(UTC) - timedelta(days=10)
        session.commit()
    finally:
        session.close()
    cycle = factory()
    try:
        from app.services.billing_engine import run_billing_cycle

        run_billing_cycle(cycle)
        cycle.commit()
    finally:
        cycle.close()

    snap = _snapshot(client)
    assert snap["subscription_counts"] == {"past_due": 1}
    mrr = {b["currency"]: b["amount_minor"] for b in snap["mrr_by_currency"]}
    assert mrr["INR"] == 199_800  # one subscription, quantity 2 x 99900


def test_mrr_normalizes_yearly_plans(client: TestClient) -> None:
    catalog = _catalog(client, unit="year", amount=120_000_00)  # 1.2M / yr
    _subscription(client, catalog)
    snap = _snapshot(client)
    mrr = {b["currency"]: b["amount_minor"] for b in snap["mrr_by_currency"]}
    # 12000000 / 12 exactly = 1,000,000 (the old 833bp approximation lost 400)
    assert mrr["INR"] == 1_000_000


def test_revenue_and_receivables(client: TestClient) -> None:
    catalog = _catalog(client)
    sub = _subscription(client, catalog)
    invoice = (
        client.get("/api/v1/invoices", params={"subscription_id": sub["id"]}).json()[0]
    )
    # Pay in full via staff manual payment.
    _login(client, STAFF)
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"]},
    )
    assert resp.status_code == 201

    snap = _snapshot(client)
    revenue = {b["currency"]: b["amount_minor"]
               for b in snap["revenue_this_month_by_currency"]}
    assert revenue["INR"] == 999_00
    assert snap["open_receivables_by_currency"] == []  # nothing open
    assert snap["overdue_invoices"] == 0


def test_receivables_count_open_and_overdue(client: TestClient) -> None:
    catalog = _catalog(client)
    sub = _subscription(client, catalog)
    invoice = (
        client.get("/api/v1/invoices", params={"subscription_id": sub["id"]}).json()[0]
    )
    factory = get_session_factory()
    session = factory()
    try:
        inv = session.get(Invoice, UUID(invoice["id"]))
        inv.due_date = datetime.now(UTC) - timedelta(days=2)
        session.commit()
    finally:
        session.close()

    snap = _snapshot(client)
    receivables = {b["currency"]: b["amount_minor"]
                   for b in snap["open_receivables_by_currency"]}
    assert receivables["INR"] == 999_00
    assert snap["overdue_invoices"] == 1


def test_analytics_is_staff_only(client: TestClient) -> None:
    catalog = _catalog(client)
    _subscription(client, catalog)
    _login(client, CUSTOMER)
    assert client.get("/api/v1/admin/analytics").status_code == 403
    _login(client, STAFF)
    assert client.get("/api/v1/admin/analytics").status_code == 200
