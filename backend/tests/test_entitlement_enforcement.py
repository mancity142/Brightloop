"""Phase 75: a declared plan feature is enforced on a shipped surface.

Webhook endpoint creation is the first enforced surface. A plan that declares
``webhooks`` gets its resolved limit applied; a plan that never declares it
keeps the surface uncapped for existing customers (the documented legacy
policy). Existing endpoints are never deleted by a downgrade.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.test_entitlements import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    STAFF,
    _catalog,
    _login,
    _seed_users,
    _set_features,
    _subscribe,
)

pytestmark = pytest.mark.usefixtures("_seed_users")


def _create_endpoint(
    client: TestClient,
    url: str,
    *,
    customer_id: str | None = None,
    expect: int = 201,
) -> dict:
    params = {"customer_id": customer_id} if customer_id else {}
    resp = client.post(
        "/api/v1/webhook-endpoints",
        params=params,
        json={"url": url, "events": ["*"]},
    )
    assert resp.status_code == expect, resp.text
    return resp.json()


def _plan_with_webhooks(client: TestClient, limit: int | None) -> dict:
    catalog = _catalog(client)
    _set_features(
        client,
        catalog["pro"]["plan_id"],
        [{"feature_key": "webhooks", "limit_value": limit}],
    )
    _subscribe(client, catalog, "pro")
    return catalog


def test_declared_limit_is_enforced_on_endpoint_creation(
    client: TestClient,
) -> None:
    _plan_with_webhooks(client, 1)
    _login(client, CUSTOMER)
    _create_endpoint(client, "https://example.com/hook-1")

    denied = _create_endpoint(
        client, "https://example.com/hook-2", expect=409
    )
    assert denied["error"]["message"] == (
        "The current plan allows at most 1 webhooks resource(s)."
    )
    assert denied["error"]["details"] == {
        "feature_key": "webhooks",
        "limit": 1,
        "current": 1,
    }


def test_zero_limit_denies_the_first_endpoint(client: TestClient) -> None:
    _plan_with_webhooks(client, 0)
    _login(client, CUSTOMER)
    _create_endpoint(client, "https://example.com/hook-1", expect=409)


def test_unlimited_feature_is_not_capped(client: TestClient) -> None:
    _plan_with_webhooks(client, None)
    _login(client, CUSTOMER)
    for index in range(3):
        _create_endpoint(client, f"https://example.com/hook-{index}")


def test_absent_feature_keeps_the_surface_uncapped(client: TestClient) -> None:
    """Legacy plans predate the feature table and must not be cut off."""
    catalog = _catalog(client)
    _subscribe(client, catalog, "pro")
    _login(client, CUSTOMER)
    for index in range(3):
        _create_endpoint(client, f"https://example.com/legacy-{index}")


def test_inactive_endpoints_still_count_towards_the_limit(
    client: TestClient,
) -> None:
    _plan_with_webhooks(client, 1)
    _login(client, CUSTOMER)
    created = _create_endpoint(client, "https://example.com/hook-1")
    paused = client.patch(
        f"/api/v1/webhook-endpoints/{created['id']}", json={"is_active": False}
    )
    assert paused.status_code == 200, paused.text
    _create_endpoint(client, "https://example.com/hook-2", expect=409)


def test_downgrade_keeps_existing_endpoints_but_blocks_new_ones(
    client: TestClient,
) -> None:
    catalog = _plan_with_webhooks(client, 2)
    _login(client, CUSTOMER)
    first = _create_endpoint(client, "https://example.com/hook-1")
    second = _create_endpoint(client, "https://example.com/hook-2")

    _login(client, ADMIN)
    _set_features(
        client,
        catalog["pro"]["plan_id"],
        [{"feature_key": "webhooks", "limit_value": 0}],
    )

    _login(client, CUSTOMER)
    listed = client.get("/api/v1/webhook-endpoints").json()
    assert [row["id"] for row in listed] == [first["id"], second["id"]]
    _create_endpoint(client, "https://example.com/hook-3", expect=409)


def test_staff_creating_for_a_customer_is_enforced_too(
    client: TestClient,
) -> None:
    _plan_with_webhooks(client, 0)
    _login(client, ADMIN)
    customer_id = next(
        user for user in client.get("/api/v1/admin/users").json()
        if user["email"] == CUSTOMER
    )["id"]

    _login(client, STAFF)
    _create_endpoint(
        client,
        "https://example.com/staff-hook",
        customer_id=customer_id,
        expect=409,
    )
