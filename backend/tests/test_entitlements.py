"""Phase 51: plan features and resolved customer entitlements."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.invoices import Invoice
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole

ADMIN = "admin@example.com"
STAFF = "staff@example.com"
CUSTOMER = "customer@example.com"
OTHER = "other@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_users")


@pytest.fixture()
def _seed_users(client: TestClient) -> None:
    session = get_session_factory()()
    try:
        session.add_all(
            [
                User(email=ADMIN, password_hash=hash_password(PASSWORD),
                     full_name="Admin", role=UserRole.admin),
                User(email=STAFF, password_hash=hash_password(PASSWORD),
                     full_name="Staff", role=UserRole.staff),
                User(email=CUSTOMER, password_hash=hash_password(PASSWORD),
                     full_name="Customer", role=UserRole.customer),
                User(email=OTHER, password_hash=hash_password(PASSWORD),
                     full_name="Other", role=UserRole.customer),
            ]
        )
        session.commit()
    finally:
        session.close()


def _login(client: TestClient, email: str = ADMIN) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200


def _user_id(client: TestClient, email: str) -> str:
    return next(
        user for user in client.get("/api/v1/admin/users").json() if user["email"] == email
    )["id"]


def _catalog(client: TestClient) -> dict:
    _login(client)
    product = client.post("/api/v1/products", json={"name": "Entitlement Suite"}).json()

    def plan(name: str, amount: int) -> dict:
        created = client.post(
            f"/api/v1/products/{product['id']}/plans",
            json={"name": name, "interval_unit": "month", "interval_count": 1},
        ).json()
        client.patch(f"/api/v1/plans/{created['id']}", json={"status": "active"})
        price = client.post(
            f"/api/v1/plans/{created['id']}/prices",
            json={"currency": "INR", "unit_amount_minor": amount},
        ).json()
        return {"plan_id": created["id"], "price_id": price["id"]}

    return {"pro": plan("Pro", 999_00), "max": plan("Max", 1999_00)}


def _set_features(client: TestClient, plan_id: str, features: list[dict]) -> list[dict]:
    resp = client.put(f"/api/v1/plans/{plan_id}/features", json={"features": features})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _subscribe(client: TestClient, catalog: dict, key: str, email: str = CUSTOMER) -> dict:
    body = {
        "customer_id": _user_id(client, email),
        "plan_id": catalog[key]["plan_id"],
        "price_id": catalog[key]["price_id"],
    }
    resp = client.post("/api/v1/subscriptions", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _entitlements(client: TestClient, params: dict | None = None) -> dict:
    resp = client.get("/api/v1/entitlements", params=params or {})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _by_key(body: dict) -> dict[str, dict]:
    return {item["feature_key"]: item for item in body["entitlements"]}


# --------------------------------------------------------------------------- #
# Plan template
# --------------------------------------------------------------------------- #


def test_plan_features_are_replaced_atomically(client: TestClient) -> None:
    catalog = _catalog(client)
    created = _set_features(
        client,
        catalog["pro"]["plan_id"],
        [
            {"feature_key": "api_calls", "limit_value": 10_000},
            {"feature_key": "storage.gb", "limit_value": None,
             "description": "Unlimited object storage"},
        ],
    )
    assert [f["feature_key"] for f in created] == ["api_calls", "storage.gb"]

    # Replace removes the old row; it does not accumulate versions.
    replaced = _set_features(
        client,
        catalog["pro"]["plan_id"],
        [{"feature_key": "seats", "limit_value": 5}],
    )
    assert [(f["feature_key"], f["limit_value"]) for f in replaced] == [("seats", 5)]

    listed = client.get(f"/api/v1/plans/{catalog['pro']['plan_id']}/features")
    assert listed.status_code == 200
    assert [f["feature_key"] for f in listed.json()] == ["seats"]


def test_feature_management_is_admin_only(client: TestClient) -> None:
    catalog = _catalog(client)
    _login(client, STAFF)
    write = client.put(
        f"/api/v1/plans/{catalog['pro']['plan_id']}/features",
        json={"features": [{"feature_key": "seats", "limit_value": 1}]},
    )
    assert write.status_code == 403
    read = client.get(f"/api/v1/plans/{catalog['pro']['plan_id']}/features")
    assert read.status_code == 200


def test_invalid_feature_payloads_are_rejected(client: TestClient) -> None:
    catalog = _catalog(client)
    plan_id = catalog["pro"]["plan_id"]

    duplicate = client.put(
        f"/api/v1/plans/{plan_id}/features",
        json={
            "features": [
                {"feature_key": "seats", "limit_value": 1},
                {"feature_key": "seats", "limit_value": 2},
            ]
        },
    )
    assert duplicate.status_code == 422

    bad_key = client.put(
        f"/api/v1/plans/{plan_id}/features",
        json={"features": [{"feature_key": "Seats!", "limit_value": 1}]},
    )
    assert bad_key.status_code == 422

    negative = client.put(
        f"/api/v1/plans/{plan_id}/features",
        json={"features": [{"feature_key": "seats", "limit_value": -1}]},
    )
    assert negative.status_code == 422

    missing = client.put(
        f"/api/v1/plans/{uuid.uuid4()}/features", json={"features": []}
    )
    assert missing.status_code == 404


# --------------------------------------------------------------------------- #
# Resolution
# --------------------------------------------------------------------------- #


def test_entitlements_follow_subscription_status(client: TestClient) -> None:
    catalog = _catalog(client)
    _set_features(
        client,
        catalog["pro"]["plan_id"],
        [
            {"feature_key": "seats", "limit_value": 5},
            {"feature_key": "storage.gb", "limit_value": None},
        ],
    )
    subscription = _subscribe(client, catalog, "pro")

    _login(client, CUSTOMER)
    active = _by_key(_entitlements(client))
    assert active["seats"]["limit_value"] == 5
    assert active["seats"]["unlimited"] is False
    assert active["storage.gb"]["unlimited"] is True
    assert active["storage.gb"]["limit_value"] is None
    assert active["seats"]["sources"] == [
        {
            "subscription_id": subscription["id"],
            "plan_id": catalog["pro"]["plan_id"],
            "status": "active",
        }
    ]

    # Paused service is not entitled to anything (pause is a staff action).
    _login(client)
    assert client.post(f"/api/v1/subscriptions/{subscription['id']}/pause").status_code == 200
    _login(client, CUSTOMER)
    assert _entitlements(client)["entitlements"] == []

    # Resuming restores access from the same recorded template.
    _login(client)
    assert client.post(f"/api/v1/subscriptions/{subscription['id']}/resume").status_code == 200
    _login(client, CUSTOMER)
    assert "seats" in _by_key(_entitlements(client))

    # Cancellation is final for access; the owner may cancel their own plan.
    cancelled = client.post(
        f"/api/v1/subscriptions/{subscription['id']}/cancel", json={"reason": "done"}
    )
    assert cancelled.status_code == 200, cancelled.text
    assert _entitlements(client)["entitlements"] == []


def test_past_due_keeps_access_until_suspension(client: TestClient) -> None:
    catalog = _catalog(client)
    _set_features(
        client, catalog["pro"]["plan_id"], [{"feature_key": "seats", "limit_value": 5}]
    )
    subscription = _subscribe(client, catalog, "pro")

    session = get_session_factory()()
    try:
        invoice = session.scalar(
            select(Invoice).where(Invoice.subscription_id == uuid.UUID(subscription["id"]))
        )
        assert invoice is not None
        invoice.due_date = datetime.now(UTC) - timedelta(days=2)
        session.commit()
    finally:
        session.close()

    _login(client)
    client.post("/api/v1/admin/billing/run").raise_for_status()
    assert client.get(f"/api/v1/subscriptions/{subscription['id']}").json()["status"] == "past_due"

    _login(client, CUSTOMER)
    assert "seats" in _by_key(_entitlements(client))

    # Suspension (expired) removes access; nothing invents it back.
    session = get_session_factory()()
    try:
        row = session.get(Subscription, uuid.UUID(subscription["id"]))
        assert row is not None
        row.status = SubscriptionStatus.expired
        session.commit()
    finally:
        session.close()
    assert _entitlements(client)["entitlements"] == []


def test_overlapping_features_take_the_largest_limit(client: TestClient) -> None:
    catalog = _catalog(client)
    _set_features(
        client,
        catalog["pro"]["plan_id"],
        [
            {"feature_key": "seats", "limit_value": 5},
            {"feature_key": "storage.gb", "limit_value": 10},
        ],
    )
    _set_features(
        client,
        catalog["max"]["plan_id"],
        [
            {"feature_key": "seats", "limit_value": 20},
            {"feature_key": "storage.gb", "limit_value": None},
            {"feature_key": "priority_support", "limit_value": 1},
        ],
    )
    pro = _subscribe(client, catalog, "pro")
    max_plan = _subscribe(client, catalog, "max")

    _login(client, CUSTOMER)
    resolved = _by_key(_entitlements(client))
    assert resolved["seats"]["limit_value"] == 20
    assert resolved["storage.gb"]["unlimited"] is True
    assert resolved["priority_support"]["limit_value"] == 1
    assert len(resolved["seats"]["sources"]) == 2
    assert {source["subscription_id"] for source in resolved["seats"]["sources"]} == {
        pro["id"],
        max_plan["id"],
    }


def test_entitlement_access_is_scoped(client: TestClient) -> None:
    catalog = _catalog(client)
    customer_id = _user_id(client, CUSTOMER)
    other_id = _user_id(client, OTHER)
    _set_features(
        client, catalog["pro"]["plan_id"], [{"feature_key": "seats", "limit_value": 5}]
    )
    _subscribe(client, catalog, "pro", email=CUSTOMER)

    # A customer passing someone else's id is still scoped to themselves.
    _login(client, CUSTOMER)
    scoped = _entitlements(client, {"customer_id": other_id})
    assert scoped["customer_id"] == customer_id
    assert "seats" in _by_key(scoped)

    # The other customer has no subscription, so no entitlement exists.
    _login(client, OTHER)
    assert _entitlements(client)["entitlements"] == []

    # Staff must name a customer; omitting it is a client error, not an
    # empty answer that could be mistaken for "no access".
    _login(client, STAFF)
    missing = client.get("/api/v1/entitlements")
    assert missing.status_code == 400
    named = _entitlements(client, {"customer_id": customer_id})
    assert "seats" in _by_key(named)


def test_staff_cannot_resolve_a_non_customer_account(client: TestClient) -> None:
    _login(client)
    admin_id = _user_id(client, ADMIN)
    _login(client, STAFF)
    resp = client.get("/api/v1/entitlements", params={"customer_id": admin_id})
    assert resp.status_code == 400
    assert "customer accounts only" in resp.text
