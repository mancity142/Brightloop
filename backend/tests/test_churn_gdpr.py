"""Phase 64: churn risk under the data-subject export and erasure rules."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.db import get_session_factory
from app.models.churn import ChurnRiskSnapshot
from app.models.invoices import Invoice
from app.models.subscriptions import Subscription
from app.services.churn_service import ChurnService
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    _create_subscription,
    _customer_id,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")


def _snapshot_with_signal(client: TestClient) -> dict:
    """Create a customer whose snapshot has a real, explainable score."""
    sub = _create_subscription(client)
    session = get_session_factory()()
    try:
        invoice = session.scalars(
            select(Invoice).where(Invoice.subscription_id == uuid.UUID(sub["id"]))
        ).first()
        assert invoice is not None
        invoice.due_date = datetime.now(UTC) + timedelta(days=30)
        subscription = session.get(Subscription, uuid.UUID(sub["id"]))
        assert subscription is not None
        subscription.cancel_at_period_end = True
        session.commit()
        assert ChurnService(session).snapshot().written == 1
        session.commit()
    finally:
        session.close()
    return sub


def _snapshot_count(customer_id: str) -> int:
    session = get_session_factory()()
    try:
        return int(
            session.scalar(
                select(func.count())
                .select_from(ChurnRiskSnapshot)
                .where(ChurnRiskSnapshot.customer_id == uuid.UUID(customer_id))
            )
            or 0
        )
    finally:
        session.close()


def test_export_includes_the_churn_score_and_its_factors(
    client: TestClient,
) -> None:
    _snapshot_with_signal(client)
    _login(client, CUSTOMER)

    exported = client.get("/api/v1/me/export")
    assert exported.status_code == 200, exported.text
    rows = exported.json()["churn_risk"]
    assert len(rows) == 1
    assert rows[0]["score"] == 55
    assert rows[0]["tier"] == "at_risk"
    assert rows[0]["factors"][0]["code"] == "scheduled_cancellation"


def test_erasure_deletes_churn_profiling(client: TestClient) -> None:
    _snapshot_with_signal(client)
    customer_id = _customer_id(client)
    assert _snapshot_count(customer_id) == 1

    _login(client, CUSTOMER)
    erased = client.post("/api/v1/me/erasure")
    assert erased.status_code == 200, erased.text

    # Profiling data has no retention duty, unlike invoices and metered usage.
    assert _snapshot_count(customer_id) == 0

    _login(client, ADMIN)
    exported = client.get(f"/api/v1/admin/users/{customer_id}/export")
    assert exported.status_code == 200, exported.text
    assert exported.json()["churn_risk"] == []
