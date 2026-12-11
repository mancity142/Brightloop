"""Sprint 2: subscription variants, plan rules, undo-cancel and auto-close."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.invoices import Invoice
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.billing_engine import run_billing_cycle

ADMIN = "admin@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_sprint2b_users")


@pytest.fixture()
def _seed_sprint2b_users(client: TestClient) -> None:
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


def _login(client: TestClient, email: str) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert resp.status_code == 200


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _catalog(
    client: TestClient,
    *,
    amount: int = 999_00,
    minimum_quantity: int = 1,
    auto_close_on_end: bool = False,
    valid_to: datetime | None = None,
) -> dict:
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    payload: dict = {
        "name": "Pro",
        "interval_unit": "month",
        "interval_count": 1,
        "minimum_quantity": minimum_quantity,
        "auto_close_on_end": auto_close_on_end,
    }
    if valid_to is not None:
        payload["valid_to"] = valid_to.isoformat()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans", json=payload
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": amount},
    ).json()
    return {
        "product_id": product["id"],
        "plan_id": plan["id"],
        "price_id": price["id"],
    }


def _subscribe(client: TestClient, catalog: dict, **overrides: object) -> dict:
    payload: dict = {
        "customer_id": _customer_id(client),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
        "quantity": 1,
    }
    payload.update(overrides)
    resp = client.post("/api/v1/subscriptions", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_direct_subscription_snapshots_variant_price(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client, amount=100_00)
    variant = client.post(
        f"/api/v1/products/{catalog['product_id']}/variants",
        json={"name": "Odoo", "price_adjustment_minor": 25_00},
    ).json()
    sub = _subscribe(client, catalog, variant_id=variant["id"])
    assert sub["number"] == "SUB-000001"
    assert sub["unit_amount_minor"] == 125_00
    assert sub["variant_label"] == "Odoo"
    assert sub["variant_price_adjustment_minor"] == 25_00


def test_plan_change_respects_minimum_quantity(client: TestClient) -> None:
    _login(client, ADMIN)
    base = _catalog(client, amount=100_00)
    sub = _subscribe(client, base)

    product = client.post("/api/v1/products", json={"name": "Bulk"}).json()
    bulk_plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={
            "name": "Bulk",
            "interval_unit": "month",
            "interval_count": 1,
            "minimum_quantity": 5,
        },
    ).json()
    client.patch(f"/api/v1/plans/{bulk_plan['id']}", json={"status": "active"})
    bulk_price = client.post(
        f"/api/v1/plans/{bulk_plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 50_00},
    ).json()

    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={
            "plan_id": bulk_plan["id"],
            "price_id": bulk_price["id"],
            "quantity": 1,
        },
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["details"]["field"] == "quantity"

    ok = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={
            "plan_id": bulk_plan["id"],
            "price_id": bulk_price["id"],
            "quantity": 5,
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["subscription"]["quantity"] == 5


def test_patch_quantity_points_at_plan_change(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    resp = client.patch(
        f"/api/v1/subscriptions/{sub['id']}", json={"quantity": 2}
    )
    assert resp.status_code == 400
    details = resp.json()["error"]["details"]
    assert details["field"] == "quantity"
    assert details["plan_change_endpoint"].endswith("/plan-change")


def test_undo_scheduled_cancellation(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    scheduled = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel",
        json={"reason": "moving away", "at_period_end": True},
    )
    assert scheduled.status_code == 200, scheduled.text
    assert scheduled.json()["cancel_at_period_end"] is True

    undone = client.post(f"/api/v1/subscriptions/{sub['id']}/undo-cancel")
    assert undone.status_code == 200, undone.text
    assert undone.json()["cancel_at_period_end"] is False
    assert undone.json()["canceled_reason"] is None

    again = client.post(f"/api/v1/subscriptions/{sub['id']}/undo-cancel")
    assert again.status_code == 409

    _login(client, CUSTOMER)
    assert client.post(
        f"/api/v1/subscriptions/{sub['id']}/undo-cancel"
    ).status_code == 403


def test_billing_cycle_expires_at_ends_at_without_renewal(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    now = datetime.now(UTC)
    catalog = _catalog(
        client,
        auto_close_on_end=True,
        valid_to=now + timedelta(days=90),
    )
    sub = _subscribe(client, catalog)
    assert sub["ends_at"] is not None

    factory = get_session_factory()
    session = factory()
    try:
        row = session.get(Subscription, UUID(sub["id"]))
        # Both the hard end and the paid period are already in the past, so a
        # naive cycle would renew. The auto-close must win.
        row.ends_at = now - timedelta(minutes=5)
        row.current_period_end = now - timedelta(days=1)
        row.current_period_start = now - timedelta(days=31)
        session.commit()
        before = session.scalar(
            select(func.count()).select_from(Invoice).where(
                Invoice.subscription_id == row.id
            )
        )
    finally:
        session.close()

    cycle = factory()
    try:
        stats = run_billing_cycle(cycle)
        cycle.commit()
        row = cycle.get(Subscription, UUID(sub["id"]))
        after = cycle.scalar(
            select(func.count()).select_from(Invoice).where(
                Invoice.subscription_id == row.id
            )
        )
    finally:
        cycle.close()

    assert row is not None
    assert row.status == SubscriptionStatus.expired
    assert stats["auto_closed"] == 1
    assert stats["renewal_invoices"] == 0
    assert after == before  # no renewal invoice was issued


def test_plan_change_rejects_unavailable_plan(client: TestClient) -> None:
    _login(client, ADMIN)
    base = _catalog(client)
    sub = _subscribe(client, base)

    now = datetime.now(UTC)
    product = client.post("/api/v1/products", json={"name": "Retired"}).json()
    retired = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={
            "name": "Retired",
            "interval_unit": "month",
            "interval_count": 1,
            "valid_from": (now - timedelta(days=30)).isoformat(),
            "valid_to": (now - timedelta(days=1)).isoformat(),
        },
    ).json()
    # Even if the plan is (incorrectly) active, the window refuses the sale.
    client.patch(f"/api/v1/plans/{retired['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{retired['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 10_00},
    ).json()

    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={"plan_id": retired["id"], "price_id": price["id"], "quantity": 1},
    )
    assert resp.status_code == 400


def _plan_on_product(
    client: TestClient, product_id: str, *, name: str, amount: int
) -> dict:
    plan = client.post(
        f"/api/v1/products/{product_id}/plans",
        json={"name": name, "interval_unit": "month", "interval_count": 1},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": amount},
    ).json()
    return {"plan_id": plan["id"], "price_id": price["id"]}


def test_plan_change_preserves_variant_adjustment_same_product(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    base = _plan_on_product(client, product["id"], name="Basic", amount=100_00)
    target = _plan_on_product(client, product["id"], name="Pro", amount=200_00)
    variant = client.post(
        f"/api/v1/products/{product['id']}/variants",
        json={"name": "Odoo", "price_adjustment_minor": 25_00},
    ).json()
    sub = _subscribe(
        client, {**base, "product_id": product["id"]}, variant_id=variant["id"]
    )
    assert sub["unit_amount_minor"] == 125_00

    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={"plan_id": target["plan_id"], "price_id": target["price_id"]},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["subscription"]["unit_amount_minor"] == 225_00
    assert body["subscription"]["variant_id"] == variant["id"]
    assert body["subscription"]["variant_label"] == "Odoo"
    assert body["subscription"]["variant_price_adjustment_minor"] == 25_00
    assert body["preview"]["new_unit_amount_minor"] == 225_00


def test_plan_change_clears_variant_on_cross_product_change(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    base = _plan_on_product(client, product["id"], name="Basic", amount=100_00)
    variant = client.post(
        f"/api/v1/products/{product['id']}/variants",
        json={"name": "Odoo", "price_adjustment_minor": 25_00},
    ).json()
    sub = _subscribe(
        client, {**base, "product_id": product["id"]}, variant_id=variant["id"]
    )

    other = client.post("/api/v1/products", json={"name": "Other"}).json()
    target = _plan_on_product(client, other["id"], name="Other Pro", amount=200_00)
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={"plan_id": target["plan_id"], "price_id": target["price_id"]},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["subscription"]["unit_amount_minor"] == 200_00
    assert body["subscription"]["variant_id"] is None
    assert body["subscription"]["variant_label"] is None
    assert body["subscription"]["variant_price_adjustment_minor"] == 0
    assert body["preview"]["new_unit_amount_minor"] == 200_00
