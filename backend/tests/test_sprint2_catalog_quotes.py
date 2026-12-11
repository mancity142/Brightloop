"""Sprint 2: catalog variants, plan sell rules and the quote workflow."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.quotes import Quote, QuoteStatus
from app.models.user import User, UserRole

ADMIN = "admin@example.com"
STAFF = "staff@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_sprint2_users")


@pytest.fixture()
def _seed_sprint2_users(client: TestClient) -> None:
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
    resp = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert resp.status_code == 200


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _product(client: TestClient, *, name: str = "Suite", cost: int = 0) -> dict:
    resp = client.post(
        "/api/v1/products", json={"name": name, "cost_price_minor": cost}
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _plan(
    client: TestClient,
    product_id: str,
    *,
    amount: int = 999_00,
    minimum_quantity: int = 1,
    valid_from: datetime | None = None,
    valid_to: datetime | None = None,
    auto_close_on_end: bool = False,
) -> dict:
    payload: dict = {
        "name": "Pro",
        "interval_unit": "month",
        "interval_count": 1,
        "minimum_quantity": minimum_quantity,
        "auto_close_on_end": auto_close_on_end,
    }
    if valid_from is not None:
        payload["valid_from"] = valid_from.isoformat()
    if valid_to is not None:
        payload["valid_to"] = valid_to.isoformat()
    resp = client.post(f"/api/v1/products/{product_id}/plans", json=payload)
    assert resp.status_code == 201, resp.text
    plan = resp.json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": amount},
    ).json()
    return {"plan_id": plan["id"], "price_id": price["id"]}


def _variant(
    client: TestClient,
    product_id: str,
    *,
    name: str = "Odoo",
    adjustment: int = 5_000,
) -> dict:
    resp = client.post(
        f"/api/v1/products/{product_id}/variants",
        json={
            "name": name,
            "attribute_name": "Brand",
            "attribute_value": name,
            "price_adjustment_minor": adjustment,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _quote(client: TestClient, catalog: dict, **overrides: object) -> dict:
    payload: dict = {
        "customer_id": _customer_id(client),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
        "quantity": 1,
    }
    payload.update(overrides)
    resp = client.post("/api/v1/quotes", json=payload)
    return {"status": resp.status_code, "body": resp.json() if resp.content else {}}


# --------------------------------------------------------------------------- #
# Catalog: cost price, variants, sell rules
# --------------------------------------------------------------------------- #


def test_product_cost_price_is_created_and_updated(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client, cost=12_345)
    assert product["cost_price_minor"] == 12_345
    updated = client.patch(
        f"/api/v1/products/{product['id']}", json={"cost_price_minor": 22_000}
    )
    assert updated.status_code == 200
    assert updated.json()["cost_price_minor"] == 22_000


def test_variant_crud_and_duplicate_name(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client)
    variant = _variant(client, product["id"])
    assert variant["price_adjustment_minor"] == 5_000
    assert variant["is_active"] is True

    listing = client.get(f"/api/v1/products/{product['id']}/variants").json()
    assert [v["name"] for v in listing] == ["Odoo"]

    duplicate = client.post(
        f"/api/v1/products/{product['id']}/variants", json={"name": "Odoo"}
    )
    assert duplicate.status_code == 409

    patched = client.patch(
        f"/api/v1/variants/{variant['id']}",
        json={"price_adjustment_minor": -1_000, "is_active": False},
    )
    assert patched.status_code == 200
    assert patched.json()["price_adjustment_minor"] == -1_000
    assert patched.json()["is_active"] is False


def test_plan_rejects_inverted_availability_window(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client)
    now = datetime.now(UTC)
    resp = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={
            "name": "Pro",
            "interval_unit": "month",
            "interval_count": 1,
            "valid_from": (now + timedelta(days=5)).isoformat(),
            "valid_to": (now + timedelta(days=1)).isoformat(),
        },
    )
    assert resp.status_code == 400


def test_plan_minimum_quantity_and_availability_are_enforced(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    product = _product(client)
    catalog = _plan(client, product["id"], minimum_quantity=3)

    too_small = _quote(client, catalog, quantity=1)
    assert too_small["status"] == 400

    customer = _customer_id(client)
    sub = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": customer,
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "quantity": 1,
        },
    )
    assert sub.status_code == 400
    assert sub.json()["error"]["details"]["minimum_quantity"] == 3

    ok = _quote(client, catalog, quantity=3)
    assert ok["status"] == 201


def test_plan_availability_window_is_enforced(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client)
    now = datetime.now(UTC)
    future = _plan(
        client, product["id"], valid_from=now + timedelta(days=2)
    )
    response = _quote(client, future)
    assert response["status"] == 400

    past = _plan(
        client,
        product["id"],
        valid_from=now - timedelta(days=10),
        valid_to=now - timedelta(days=1),
    )
    response = _quote(client, past)
    assert response["status"] == 400


def test_auto_close_plan_sets_subscription_ends_at(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client)
    now = datetime.now(UTC)
    valid_to = now + timedelta(days=30)
    catalog = _plan(
        client,
        product["id"],
        valid_to=valid_to,
        auto_close_on_end=True,
    )
    sub = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": _customer_id(client),
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "quantity": 1,
        },
    )
    assert sub.status_code == 201, sub.text
    assert sub.json()["ends_at"] is not None
    assert sub.json()["number"] == "SUB-000001"


# --------------------------------------------------------------------------- #
# Quotes: variants, numbering, templates, lines, terms, expiry
# --------------------------------------------------------------------------- #


def test_quote_applies_variant_adjustment_and_snapshot(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client)
    catalog = _plan(client, product["id"], amount=999_00)
    variant = _variant(client, product["id"], adjustment=5_000)

    response = _quote(client, catalog, variant_id=variant["id"])
    assert response["status"] == 201, response["body"]
    body = response["body"]
    assert body["unit_amount_minor"] == 999_00 + 5_000
    assert body["variant_label"] == "Odoo"
    assert body["variant_price_adjustment_minor"] == 5_000
    assert body["line_items"][0]["variant_label"] == "Odoo"
    assert body["line_items"][0]["variant_price_adjustment_minor"] == 5_000


def test_quote_rejects_variant_from_another_product(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client, name="Suite")
    other = _product(client, name="Other")
    catalog = _plan(client, product["id"])
    foreign = _variant(client, other["id"])

    response = _quote(client, catalog, variant_id=foreign["id"])
    assert response["status"] == 400


def test_quote_numbers_are_sequential(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client)
    catalog = _plan(client, product["id"])
    first = _quote(client, catalog)
    second = _quote(client, catalog)
    assert first["body"]["number"] == "QT-000001"
    assert second["body"]["number"] == "QT-000002"


def test_quote_template_copies_lines_and_payment_terms(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client, name="Suite")
    catalog = _plan(client, product["id"], amount=100_00)
    extra = _product(client, name="Add-on")

    template = client.post(
        "/api/v1/quotes/templates",
        json={
            "name": "Standard",
            "default_payment_terms_days": 15,
            "line_items": [
                {
                    "product_id": product["id"],
                    "description": "Suite seats",
                    "quantity": 2,
                    "unit_amount_minor": 100_00,
                },
                {
                    "product_id": extra["id"],
                    "description": "Add-on",
                    "quantity": 1,
                    "unit_amount_minor": 50_00,
                },
            ],
        },
    )
    assert template.status_code == 201, template.text
    tmpl = template.json()
    assert len(tmpl["line_items"]) == 2

    response = _quote(client, catalog, template_id=tmpl["id"])
    assert response["status"] == 201, response["body"]
    body = response["body"]
    assert body["template_id"] == tmpl["id"]
    assert body["payment_terms_days"] == 15
    assert len(body["line_items"]) == 2
    assert body["subtotal_minor"] == 250_00
    assert body["total_minor"] == 250_00


def test_template_duplicate_name_conflicts(client: TestClient) -> None:
    _login(client, ADMIN)
    body = {"name": "Standard"}
    assert client.post("/api/v1/quotes/templates", json=body).status_code == 201
    assert client.post("/api/v1/quotes/templates", json=body).status_code == 409


def test_multiline_quote_allocates_discount_and_tax(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client, name="Suite")
    catalog = _plan(client, product["id"], amount=100_00)
    extra = _product(client, name="Add-on")
    tax = client.post(
        "/api/v1/taxes", json={"name": "GST", "basis_points": 1000}
    ).json()
    discount = client.post(
        "/api/v1/discounts",
        json={
            "code": "SAVE50",
            "name": "Save 50",
            "type": "fixed",
            "value": 50,
            "currency": "INR",
            "duration": "forever",
        },
    )
    assert discount.status_code == 201, discount.text

    response = _quote(
        client,
        catalog,
        tax_rate_id=tax["id"],
        discount_id=discount.json()["id"],
        line_items=[
            {
                "product_id": product["id"],
                "quantity": 2,
                "unit_amount_minor": 100,
            },
            {
                "product_id": extra["id"],
                "quantity": 1,
                "unit_amount_minor": 50,
            },
        ],
    )
    assert response["status"] == 201, response["body"]
    body = response["body"]
    assert body["subtotal_minor"] == 250
    assert body["discount_minor"] == 50
    assert body["tax_minor"] == 20  # 10% of 160 and 40
    assert body["total_minor"] == 220
    shares = [line["discount_minor"] for line in body["line_items"]]
    assert shares == [40, 10]
    assert sum(line["line_total_minor"] for line in body["line_items"]) == 220


def test_expired_quote_is_persisted_even_though_accept_fails(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    product = _product(client)
    catalog = _plan(client, product["id"])
    quote = _quote(client, catalog)["body"]
    assert client.post(f"/api/v1/quotes/{quote['id']}/send").status_code == 200

    factory = get_session_factory()
    session = factory()
    try:
        row = session.get(Quote, UUID(quote["id"]))
        row.expires_at = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()

    accepted = client.post(f"/api/v1/quotes/{quote['id']}/accept")
    assert accepted.status_code == 400

    session = factory()
    try:
        row = session.get(Quote, UUID(quote["id"]))
        assert row is not None
        assert row.status == QuoteStatus.expired
    finally:
        session.close()


def test_plan_availability_window_can_be_cleared(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client)
    now = datetime.now(UTC)
    response = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={
            "name": "Pro",
            "interval_unit": "month",
            "interval_count": 1,
            "valid_from": (now - timedelta(days=1)).isoformat(),
            "valid_to": (now + timedelta(days=30)).isoformat(),
        },
    )
    assert response.status_code == 201, response.text
    plan = response.json()
    assert plan["valid_from"] is not None
    assert plan["valid_to"] is not None

    cleared = client.patch(
        f"/api/v1/plans/{plan['id']}",
        json={"clear_valid_from": True, "clear_valid_to": True},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["valid_from"] is None
    assert cleared.json()["valid_to"] is None


def test_quote_uses_template_default_validity_when_omitted(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    product = _product(client)
    catalog = _plan(client, product["id"])
    template = client.post(
        "/api/v1/quotes/templates",
        json={"name": "Short lived", "default_validity_days": 7},
    )
    assert template.status_code == 201, template.text

    response = _quote(client, catalog, template_id=template.json()["id"])
    assert response["status"] == 201, response["body"]
    expires = datetime.fromisoformat(response["body"]["expires_at"])
    delta = expires - datetime.now(UTC)
    assert timedelta(days=6, hours=23) < delta < timedelta(days=7, minutes=1)


def test_accepted_multiline_quote_bills_the_plan_line(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client, name="Suite")
    catalog = _plan(client, product["id"], amount=100_00)
    extra = _product(client, name="Add-on")

    quote = _quote(
        client,
        catalog,
        quantity=1,
        line_items=[
            {
                "product_id": product["id"],
                "quantity": 3,
                "unit_amount_minor": 100_00,
            },
            {
                "product_id": extra["id"],
                "quantity": 2,
                "unit_amount_minor": 50_00,
            },
        ],
    )["body"]
    assert client.post(f"/api/v1/quotes/{quote['id']}/send").status_code == 200
    accepted = client.post(f"/api/v1/quotes/{quote['id']}/accept")
    assert accepted.status_code == 200, accepted.text

    subs = client.get("/api/v1/subscriptions").json()
    sub = next(row for row in subs if row["quote_id"] == quote["id"])
    assert sub["quantity"] == 3
    assert sub["unit_amount_minor"] == 100_00


def test_available_plans_hide_out_of_window_plans(client: TestClient) -> None:
    _login(client, ADMIN)
    product = _product(client)
    live = _plan(client, product["id"])
    now = datetime.now(UTC)
    expired = _plan(
        client,
        product["id"],
        valid_from=now - timedelta(days=10),
        valid_to=now - timedelta(days=1),
    )

    listing = client.get("/api/v1/catalog/plans?currency=INR").json()
    ids = {row["plan_id"] for row in listing}
    assert live["plan_id"] in ids
    assert expired["plan_id"] not in ids
