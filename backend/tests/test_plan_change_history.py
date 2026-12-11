"""Phase 66: durable subscription plan-change history.

The table is written in the same transaction as the change, regardless of
whether any webhook endpoint is subscribed, and exposes the normalised monthly
delta the forecast consumes.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.test_plan_change import (  # noqa: F401  (fixture registration)
    _change_body,
    _seed_users,
    _setup,
    _shift_period,
    _subscribe,
)

pytestmark = pytest.mark.usefixtures("_seed_users")


def _change(client: TestClient, sub_id: str, setup: dict, plan: str) -> dict:
    response = client.post(
        f"/api/v1/subscriptions/{sub_id}/plan-change",
        json=_change_body(setup, plan),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _history(client: TestClient, sub_id: str) -> list[dict]:
    response = client.get(f"/api/v1/subscriptions/{sub_id}/plan-changes")
    assert response.status_code == 200, response.text
    return response.json()


def test_upgrade_records_from_to_and_positive_monthly_delta(
    client: TestClient,
) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    _shift_period(sub["id"], start_days=-20, end_days=10)

    changed = _change(client, sub["id"], setup, "Max")
    history = _history(client, sub["id"])

    assert len(history) == 1
    row = history[0]
    assert row["from_plan_id"] == setup["plans"]["Pro"]["plan_id"]
    assert row["to_plan_id"] == setup["plans"]["Max"]["plan_id"]
    assert row["from_price_id"] == setup["plans"]["Pro"]["price_id"]
    assert row["to_price_id"] == setup["plans"]["Max"]["price_id"]
    assert row["from_quantity"] == 1
    assert row["to_quantity"] == 1
    assert row["currency"] == "INR"
    # Pro 999.00 -> Max 2999.00: +2000.00 per month, in minor units.
    assert row["mrr_delta_minor"] == 200_000
    assert row["change_kind"] == "upgrade"
    assert row["proration_invoice_id"] is not None
    assert row["proration_invoice_id"] == changed["invoice"]["id"]
    assert row["actor_id"] is not None


def test_downgrade_is_negative_and_creates_no_proration_invoice(
    client: TestClient,
) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Max")
    _shift_period(sub["id"], start_days=-20, end_days=10)

    changed = _change(client, sub["id"], setup, "Pro")
    row = _history(client, sub["id"])[0]

    assert changed["invoice"] is None
    assert row["mrr_delta_minor"] == -200_000
    assert row["change_kind"] == "downgrade"
    assert row["proration_invoice_id"] is None


def test_preview_writes_nothing(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    _shift_period(sub["id"], start_days=-20, end_days=10)

    preview = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change/preview",
        json=_change_body(setup, "Max"),
    )
    assert preview.status_code == 200, preview.text
    assert _history(client, sub["id"]) == []


def test_rejected_change_writes_nothing(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")

    rejected = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json=_change_body(setup, "Pro"),
    )
    assert rejected.status_code == 409, rejected.text
    assert _history(client, sub["id"]) == []


def test_history_requires_authentication(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")

    client.post("/api/v1/auth/logout")
    assert (
        client.get(f"/api/v1/subscriptions/{sub['id']}/plan-changes").status_code
        == 401
    )


def test_two_changes_are_ordered_oldest_first(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    _shift_period(sub["id"], start_days=-20, end_days=10)
    _change(client, sub["id"], setup, "Max")
    _change(client, sub["id"], setup, "Pro")

    history = _history(client, sub["id"])
    assert [row["change_kind"] for row in history] == ["upgrade", "downgrade"]
    assert [row["mrr_delta_minor"] for row in history] == [200_000, -200_000]


def test_webhook_independence(client: TestClient) -> None:
    """No webhook endpoint exists in these tests, yet history is written.

    The old ``subscription.plan_changed`` event is a no-op without an active
    endpoint, which is exactly why this table exists.
    """
    from sqlalchemy import func, select

    from app.core.db import get_session_factory
    from app.models.webhooks import WebhookEvent

    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    _shift_period(sub["id"], start_days=-20, end_days=10)
    _change(client, sub["id"], setup, "Max")

    session = get_session_factory()()
    try:
        events = session.scalar(select(func.count()).select_from(WebhookEvent))
    finally:
        session.close()
    assert events == 0
    assert len(_history(client, sub["id"])) == 1


def test_quantity_only_change_is_recorded_as_history(client: TestClient) -> None:
    """A seat change goes through plan-change and writes durable history."""
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")

    rejected = client.patch(
        f"/api/v1/subscriptions/{sub['id']}", json={"quantity": 3}
    )
    assert rejected.status_code == 400

    response = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={
            "plan_id": setup["plans"]["Pro"]["plan_id"],
            "price_id": setup["plans"]["Pro"]["price_id"],
            "quantity": 3,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["subscription"]["quantity"] == 3

    history = _history(client, sub["id"])
    assert len(history) == 1
    row = history[0]
    assert row["from_plan_id"] == setup["plans"]["Pro"]["plan_id"]
    assert row["to_plan_id"] == setup["plans"]["Pro"]["plan_id"]
    assert row["from_price_id"] == setup["plans"]["Pro"]["price_id"]
    assert row["to_price_id"] == setup["plans"]["Pro"]["price_id"]
    assert row["from_quantity"] == 1
    assert row["to_quantity"] == 3
    assert row["to_unit_amount_minor"] == 999_00
    # Pro is 999.00 per month; two extra seats add 1,998.00.
    assert row["mrr_delta_minor"] == 2 * 999_00
    assert row["change_kind"] == "upgrade"
    # The plan-change endpoint bills the positive difference immediately.
    assert row["proration_invoice_id"] is not None
    assert row["actor_id"] is not None


def test_noop_quantity_change_writes_no_history(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")

    response = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={
            "plan_id": setup["plans"]["Pro"]["plan_id"],
            "price_id": setup["plans"]["Pro"]["price_id"],
            "quantity": 1,
        },
    )
    assert response.status_code == 409, response.text
    assert _history(client, sub["id"]) == []
