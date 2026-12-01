"""Phase 63: metered usage under the data-subject export and erasure rules."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    _create_subscription,
    _customer_id,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

USAGE = "/api/v1/subscriptions/{subscription_id}/usage"


def _report(client: TestClient, subscription_id: str) -> None:
    response = client.post(
        USAGE.format(subscription_id=subscription_id),
        json={
            "samples": [
                {
                    "metric_key": "api.calls",
                    "quantity": 10,
                    "occurred_at": "2026-06-30T10:00:00Z",
                    "idempotency_key": "export-1",
                }
            ]
        },
    )
    assert response.status_code == 200, response.text


def test_export_includes_metered_usage(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    _report(client, sub["id"])

    exported = client.get("/api/v1/me/export")
    assert exported.status_code == 200, exported.text
    rows = exported.json()["usage"]
    assert len(rows) == 1
    assert {
        key: rows[0][key]
        for key in ("subscription_id", "metric_key", "quantity", "source")
    } == {
        "subscription_id": sub["id"],
        "metric_key": "api.calls",
        "quantity": 10,
        "source": "api",
    }


def test_erasure_keeps_usage_as_charge_evidence(client: TestClient) -> None:
    sub = _create_subscription(client)
    customer_id = _customer_id(client)
    _login(client, CUSTOMER)
    _report(client, sub["id"])

    erased = client.post("/api/v1/me/erasure")
    assert erased.status_code == 200, erased.text

    _login(client, ADMIN)
    exported = client.get(f"/api/v1/admin/users/{customer_id}/export")
    assert exported.status_code == 200, exported.text
    body = exported.json()
    assert body["subject"]["email"].startswith("deleted+")
    assert len(body["usage"]) == 1
