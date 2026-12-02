"""Phase 64: churn risk HTTP surface, RBAC and snapshot persistence."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.db import get_session_factory
from app.models.churn import ChurnRiskSnapshot
from app.models.invoices import Invoice
from app.models.subscriptions import Subscription, SubscriptionStatus
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    PASSWORD,
    STAFF,
    _catalog,
    _create_subscription,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

RISK = "/api/v1/admin/churn-risk"
SNAPSHOT = "/api/v1/admin/churn-risk/snapshot"
CUSTOMER_RISK = "/api/v1/admin/customers/{customer_id}/churn-risk"


def _prepare(sub: dict, *, scheduled: bool = False) -> None:
    """Keep the seeded invoice from accidentally counting as overdue."""
    session = get_session_factory()()
    try:
        invoice = session.scalars(
            select(Invoice).where(Invoice.subscription_id == uuid.UUID(sub["id"]))
        ).first()
        assert invoice is not None
        invoice.due_date = datetime.now(UTC) + timedelta(days=30)
        if scheduled:
            subscription = session.get(Subscription, uuid.UUID(sub["id"]))
            assert subscription is not None
            subscription.cancel_at_period_end = True
        session.commit()
    finally:
        session.close()


def _create_customer(client: TestClient, email: str) -> str:
    _login(client, ADMIN)
    created = client.post(
        "/api/v1/admin/users",
        json={
            "email": email,
            "password": PASSWORD,
            "full_name": "Second",
            "role": "customer",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _subscription_for(client: TestClient, customer_id: str) -> dict:
    catalog = _catalog(client)
    response = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": customer_id,
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "tax_rate_id": catalog["tax_rate_id"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


# --------------------------------------------------------------------------- #
# Access control
# --------------------------------------------------------------------------- #


def test_churn_endpoints_require_authentication(client: TestClient) -> None:
    assert client.get(RISK).status_code == 401
    assert client.get(CUSTOMER_RISK.format(customer_id=uuid.uuid4())).status_code == 401
    assert client.post(SNAPSHOT).status_code == 401


def test_customers_cannot_read_or_write_churn_risk(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    assert client.get(RISK).status_code == 403
    assert (
        client.get(CUSTOMER_RISK.format(customer_id=sub["customer_id"])).status_code
        == 403
    )
    assert client.post(SNAPSHOT).status_code == 403


def test_staff_can_read_but_not_snapshot(client: TestClient) -> None:
    _create_subscription(client)
    _login(client, STAFF)
    assert client.get(RISK).status_code == 200
    assert client.post(SNAPSHOT).status_code == 403


# --------------------------------------------------------------------------- #
# Listing and filters
# --------------------------------------------------------------------------- #


def test_list_returns_scores_counts_and_reasons(client: TestClient) -> None:
    sub = _create_subscription(client)
    _prepare(sub, scheduled=True)
    _login(client, STAFF)

    response = client.get(RISK)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scored_customers"] == 1
    assert body["counts"] == {
        "low": 0,
        "watch": 0,
        "at_risk": 1,
        "critical": 0,
    }
    risk = body["risks"][0]
    assert risk["customer_id"] == sub["customer_id"]
    assert risk["customer_email"] == CUSTOMER
    assert risk["score"] == 55
    assert risk["tier"] == "at_risk"
    assert risk["factors"][0]["code"] == "scheduled_cancellation"
    assert "cancellation" in risk["action"]


def test_filters_narrow_the_list_but_not_the_counts(client: TestClient) -> None:
    risky = _create_subscription(client)
    _prepare(risky, scheduled=True)
    calm = _subscription_for(client, _create_customer(client, "calm@example.com"))
    _prepare(calm)

    _login(client, STAFF)
    only_risky = client.get(RISK, params={"tier": "at_risk"}).json()
    assert [row["customer_id"] for row in only_risky["risks"]] == [risky["customer_id"]]
    assert only_risky["scored_customers"] == 2
    assert only_risky["counts"]["low"] == 1
    assert only_risky["counts"]["at_risk"] == 1

    assert client.get(RISK, params={"tier": "critical"}).json()["risks"] == []
    assert client.get(RISK, params={"min_score": 56}).json()["risks"] == []
    assert len(client.get(RISK, params={"limit": 1}).json()["risks"]) == 1


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 201}, {"min_score": -1}, {"min_score": 101}],
)
def test_list_rejects_out_of_range_filters(
    client: TestClient, params: dict
) -> None:
    _login(client, STAFF)
    assert client.get(RISK, params=params).status_code == 422


# --------------------------------------------------------------------------- #
# One customer and history
# --------------------------------------------------------------------------- #


def test_customer_detail_reports_current_score_and_history(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    _prepare(sub, scheduled=True)
    _login(client, ADMIN)
    assert client.post(SNAPSHOT).json()["written"] == 1

    response = client.get(CUSTOMER_RISK.format(customer_id=sub["customer_id"]))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["customer_email"] == CUSTOMER
    assert body["current"]["score"] == 55
    assert len(body["history"]) == 1
    assert body["history"][0]["score"] == 55
    assert body["history"][0]["factors"][0]["code"] == "scheduled_cancellation"


def test_customer_without_a_live_subscription_has_no_current_score(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = get_session_factory()()
    try:
        subscription = session.get(Subscription, uuid.UUID(sub["id"]))
        assert subscription is not None
        subscription.status = SubscriptionStatus.canceled
        session.commit()
    finally:
        session.close()

    _login(client, STAFF)
    body = client.get(
        CUSTOMER_RISK.format(customer_id=sub["customer_id"])
    ).json()
    assert body["current"] is None
    assert body["history"] == []


def test_unknown_customer_is_a_404(client: TestClient) -> None:
    _login(client, STAFF)
    assert (
        client.get(CUSTOMER_RISK.format(customer_id=uuid.uuid4())).status_code == 404
    )


# --------------------------------------------------------------------------- #
# Snapshot writes
# --------------------------------------------------------------------------- #


def test_snapshot_is_admin_only_and_idempotent(client: TestClient) -> None:
    sub = _create_subscription(client)
    _prepare(sub, scheduled=True)
    _login(client, ADMIN)

    first = client.post(SNAPSHOT)
    assert first.status_code == 200, first.text
    assert first.json()["written"] == 1
    assert first.json()["skipped"] is False

    second = client.post(SNAPSHOT)
    second_body = second.json()
    assert (second_body["written"], second_body["skipped"]) == (0, True)

    forced = client.post(SNAPSHOT, params={"force": "true"})
    assert forced.json()["written"] == 1
    assert forced.json()["skipped"] is False

    session = get_session_factory()()
    try:
        rows = session.scalars(select(ChurnRiskSnapshot)).all()
    finally:
        session.close()
    assert len(rows) == 1
