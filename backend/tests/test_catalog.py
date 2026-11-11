"""Phase 2 tests: product catalog (products, plans, prices, taxes) + RBAC."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

ADMIN = "admin@example.com"
PASSWORD = "Str0ng!Pass"


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #


@pytest.fixture()
def admin_client(client: TestClient) -> TestClient:
    from app.core.db import get_session_factory
    from app.core.security import hash_password
    from app.models.user import User, UserRole

    factory = get_session_factory()
    session = factory()
    try:
        session.add(
            User(
                email=ADMIN,
                password_hash=hash_password(PASSWORD),
                full_name="Admin",
                role=UserRole.admin,
            )
        )
        session.commit()
    finally:
        session.close()
    resp = client.post("/api/v1/auth/login", json={"email": ADMIN, "password": PASSWORD})
    assert resp.status_code == 200
    return client


@pytest.fixture()
def staff_client(client: TestClient, admin_client: TestClient) -> TestClient:
    resp = admin_client.post(
        "/api/v1/admin/users",
        json={"email": "staff@example.com", "password": PASSWORD,
              "full_name": "Staffer", "role": "staff"},
    )
    assert resp.status_code == 201
    resp = client.post(
        "/api/v1/auth/login", json={"email": "staff@example.com", "password": PASSWORD}
    )
    assert resp.status_code == 200
    return client


def make_product(client: TestClient, name: str = "CRM Suite") -> dict:
    resp = client.post("/api/v1/products", json={"name": name})
    assert resp.status_code == 201, resp.text
    return resp.json()


def make_plan(client: TestClient, product_id: str, name: str = "Pro") -> dict:
    resp = client.post(
        f"/api/v1/products/{product_id}/plans",
        json={
            "name": name,
            "interval_unit": "month",
            "interval_count": 1,
            "trial_days": 14,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def make_price(client: TestClient, plan_id: str, amount: int = 999_00) -> dict:
    resp = client.post(
        f"/api/v1/plans/{plan_id}/prices",
        json={"currency": "INR", "unit_amount_minor": amount},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# --------------------------------------------------------------------------- #
# Products
# --------------------------------------------------------------------------- #


def test_create_and_get_product(admin_client: TestClient) -> None:
    body = make_product(admin_client)
    got = admin_client.get(f"/api/v1/products/{body['id']}")
    assert got.status_code == 200
    assert got.json()["name"] == "CRM Suite"
    assert got.json()["is_archived"] is False


def test_update_and_archive_product(admin_client: TestClient) -> None:
    body = make_product(admin_client)
    resp = admin_client.patch(
        f"/api/v1/products/{body['id']}",
        json={"name": "Renamed", "description": "desc", "is_archived": True},
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Renamed"
    assert resp.json()["is_archived"] is True


def test_list_products(admin_client: TestClient) -> None:
    make_product(admin_client, "A")
    make_product(admin_client, "B")
    listing = admin_client.get("/api/v1/products")
    assert listing.status_code == 200
    assert len(listing.json()) == 2


def test_get_missing_product_is_404(admin_client: TestClient) -> None:
    resp = admin_client.get("/api/v1/products/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


def test_malformed_uuid_is_422(admin_client: TestClient) -> None:
    # Path params are typed as UUID: malformed values are rejected by the
    # schema layer with the standard error envelope.
    resp = admin_client.get("/api/v1/products/not-a-uuid")
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"


# --------------------------------------------------------------------------- #
# Plans & status machine
# --------------------------------------------------------------------------- #


def test_create_plan_defaults_to_draft(admin_client: TestClient) -> None:
    product = make_product(admin_client)
    plan = make_plan(admin_client, product["id"])
    assert plan["status"] == "draft"
    assert plan["interval_count"] == 1
    assert plan["trial_days"] == 14


def test_plan_for_missing_product_is_404(admin_client: TestClient) -> None:
    resp = admin_client.post(
        "/api/v1/products/00000000-0000-0000-0000-000000000000/plans",
        json={"name": "X", "interval_unit": "month"},
    )
    assert resp.status_code == 404


def test_plan_status_transitions(admin_client: TestClient) -> None:
    product = make_product(admin_client)
    plan = make_plan(admin_client, product["id"])
    plan_url = f"/api/v1/plans/{plan['id']}"

    draft_to_archived = admin_client.patch(plan_url, json={"status": "archived"})
    assert draft_to_archived.status_code == 200  # draft -> archived allowed
    frozen = admin_client.patch(plan_url, json={"status": "active"})
    assert frozen.status_code == 400  # archived is final
    assert frozen.json()["error"]["code"] == "validation_error"


def test_draft_to_active_then_archived(admin_client: TestClient) -> None:
    product = make_product(admin_client)
    plan = make_plan(admin_client, product["id"])
    plan_url = f"/api/v1/plans/{plan['id']}"

    assert admin_client.patch(plan_url, json={"status": "active"}).status_code == 200
    assert admin_client.patch(plan_url, json={"status": "archived"}).status_code == 200


# --------------------------------------------------------------------------- #
# Prices
# --------------------------------------------------------------------------- #


def test_create_price_and_duplicate_currency_conflict(admin_client: TestClient) -> None:
    product = make_product(admin_client)
    plan = make_plan(admin_client, product["id"])
    price = make_price(admin_client, plan["id"], 999_00)
    assert price["currency"] == "INR"
    assert price["unit_amount_minor"] == 999_00

    dup = admin_client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 499_00},
    )
    assert dup.status_code == 409


def test_price_currency_validation(admin_client: TestClient) -> None:
    product = make_product(admin_client)
    plan = make_plan(admin_client, product["id"])
    bad = admin_client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "XYZ", "unit_amount_minor": 100},
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["details"]["field"] == "currency"

    zero = admin_client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 0},
    )
    assert zero.status_code == 422  # schema-level (gt=0)


def test_price_amounts_are_integers(admin_client: TestClient) -> None:
    product = make_product(admin_client)
    plan = make_plan(admin_client, product["id"])
    resp = admin_client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 999.50},
    )
    assert resp.status_code == 422  # floats never accepted for money


def test_prices_listed_per_plan(admin_client: TestClient) -> None:
    product = make_product(admin_client)
    plan = make_plan(admin_client, product["id"])
    make_price(admin_client, plan["id"], 999_00)
    listing = admin_client.get(f"/api/v1/plans/{plan['id']}/prices")
    assert listing.status_code == 200
    assert len(listing.json()) == 1


# --------------------------------------------------------------------------- #
# Taxes
# --------------------------------------------------------------------------- #


def test_tax_crud_and_single_default(admin_client: TestClient) -> None:
    first = admin_client.post(
        "/api/v1/taxes", json={"name": "GST", "basis_points": 1800, "is_default": True}
    )
    assert first.status_code == 201
    assert first.json()["is_default"] is True

    second = admin_client.post(
        "/api/v1/taxes", json={"name": "Service", "basis_points": 500, "is_default": True}
    )
    assert second.status_code == 201

    listing = admin_client.get("/api/v1/taxes").json()
    defaults = [t for t in listing if t["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["name"] == "Service"


def test_default_tax_cannot_be_deactivated(admin_client: TestClient) -> None:
    tax = admin_client.post(
        "/api/v1/taxes", json={"name": "GST", "basis_points": 1800, "is_default": True}
    ).json()
    resp = admin_client.patch(f"/api/v1/taxes/{tax['id']}", json={"is_active": False})
    assert resp.status_code == 400
    assert resp.json()["error"]["details"]["field"] == "is_active"


def test_tax_basis_points_bounds(admin_client: TestClient) -> None:
    resp = admin_client.post("/api/v1/taxes", json={"name": "X", "basis_points": 10001})
    assert resp.status_code == 422


# --------------------------------------------------------------------------- #
# RBAC
# --------------------------------------------------------------------------- #


def test_staff_can_read_but_not_write(staff_client: TestClient) -> None:
    assert staff_client.get("/api/v1/products").status_code == 200
    assert staff_client.get("/api/v1/taxes").status_code == 200

    denied = staff_client.post("/api/v1/products", json={"name": "Nope"})
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "permission_denied"


def test_customer_cannot_read_catalog(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/auth/register",
        json={"email": "cust@example.com", "password": PASSWORD, "full_name": "Cust"},
    )
    assert resp.status_code == 201
    resp = client.post("/api/v1/auth/login", json={"email": "cust@example.com",
                                                  "password": PASSWORD})
    assert resp.status_code == 200
    assert client.get("/api/v1/products").status_code == 403
    assert client.get("/api/v1/taxes").status_code == 403


def test_anonymous_cannot_access_catalog(client: TestClient) -> None:
    assert client.get("/api/v1/products").status_code == 401
