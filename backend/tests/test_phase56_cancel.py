"""Phase 56: cancel-at-period-end and the injectable clock."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.clock import FrozenClock, use_clock
from app.core.db import get_session_factory
from app.models.invoices import Invoice
from app.models.subscriptions import Subscription
from app.services.billing_engine import run_billing_cycle
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    CUSTOMER,
    _create_subscription,
    _login,
    _run_cycle,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")


def _run_at(moment: datetime) -> dict:
    session = get_session_factory()()
    try:
        stats = run_billing_cycle(session, now=moment)
        session.commit()
        return stats
    finally:
        session.close()


def _invoices_for(sub_id: str) -> list[dict]:
    session = get_session_factory()()
    try:
        return [
            {"id": str(i.id), "status": i.status.value}
            for i in session.query(Invoice).filter(
                Invoice.subscription_id == uuid.UUID(sub_id)
            )
        ]
    finally:
        session.close()


def _subscription_row(sub_id: str) -> Subscription:
    session = get_session_factory()()
    try:
        return session.get(Subscription, uuid.UUID(sub_id))
    finally:
        session.close()


def test_schedule_cancel_at_trial_end_issues_no_invoice(
    client: TestClient,
) -> None:
    sub = _create_subscription(client, trial_days=14)
    assert sub["status"] == "trialing"
    assert sub["trial_ends_at"] is not None
    assert _invoices_for(sub["id"]) == []

    _login(client, CUSTOMER)
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel",
        json={"reason": "Trial not for us", "at_period_end": True},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "trialing"
    assert resp.json()["cancel_at_period_end"] is True
    assert resp.json()["canceled_at"] is None

    trial_end = datetime.fromisoformat(sub["trial_ends_at"])
    stats = _run_at(trial_end + timedelta(seconds=1))
    assert stats["scheduled_cancellations"] == 1
    assert stats["first_invoices"] == 0

    final = _subscription_row(sub["id"])
    assert final.status.value == "canceled"
    assert final.canceled_at is not None
    assert _invoices_for(sub["id"]) == []


def test_schedule_cancel_at_active_period_end_skips_renewal(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    assert sub["status"] == "active"
    assert len(_invoices_for(sub["id"])) == 1

    _login(client, CUSTOMER)
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel",
        json={"at_period_end": True},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "active"

    period_end = datetime.fromisoformat(sub["current_period_end"])
    stats = _run_at(period_end + timedelta(seconds=1))
    assert stats["scheduled_cancellations"] == 1
    assert stats["renewal_invoices"] == 0

    assert _subscription_row(sub["id"]).status.value == "canceled"
    invoices = _invoices_for(sub["id"])
    assert len(invoices) == 1  # the already-issued invoice only


def test_immediate_cancel_still_works(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel",
        json={"reason": "Now", "at_period_end": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "canceled"
    assert body["cancel_at_period_end"] is False
    assert body["canceled_at"] is not None


def test_past_due_subscription_can_still_schedule_cancel(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    period_end = datetime.fromisoformat(sub["current_period_end"])

    session = get_session_factory()()
    try:
        invoice = session.query(Invoice).filter(
            Invoice.subscription_id == uuid.UUID(sub["id"])
        ).one()
        invoice.due_date = datetime.fromisoformat(sub["created_at"]) - timedelta(days=1)
        session.commit()
    finally:
        session.close()
    _run_at(datetime.fromisoformat(sub["created_at"]))
    assert _subscription_row(sub["id"]).status.value == "past_due"

    _login(client, CUSTOMER)
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel",
        json={"at_period_end": True},
    )
    assert resp.status_code == 200
    assert resp.json()["cancel_at_period_end"] is True

    _run_at(period_end + timedelta(seconds=1))
    assert _subscription_row(sub["id"]).status.value == "canceled"


def test_injected_clock_drives_issuance_and_renewal(
    client: TestClient,
) -> None:
    from app.core.clock import SystemClock

    frozen = FrozenClock(datetime(2030, 1, 1, 12, 0, tzinfo=UTC))
    client.app.state.clock = frozen
    try:
        sub = _create_subscription(client)
    finally:
        client.app.state.clock = SystemClock()

    session = get_session_factory()()
    try:
        invoice = session.query(Invoice).filter(
            Invoice.subscription_id == uuid.UUID(sub["id"])
        ).one()
        assert invoice.issued_at == frozen.instant
    finally:
        session.close()

    period_end = datetime.fromisoformat(sub["current_period_end"])
    with use_clock(FrozenClock(period_end + timedelta(seconds=1))):
        stats = _run_cycle()
    assert stats["renewal_invoices"] == 1
    session = get_session_factory()()
    try:
        issued = [
            i.issued_at
            for i in session.query(Invoice).filter(
                Invoice.subscription_id == uuid.UUID(sub["id"])
            )
        ]
        assert period_end + timedelta(seconds=1) in issued
    finally:
        session.close()


def test_past_due_step_takes_a_subscription_lock(client: TestClient) -> None:
    """Regression: past_due must not overwrite a concurrent cancel.

    The invoice row lock alone does not serialize with cancel/pause, so the
    cycle must lock the subscription before deciding its status.
    """
    from sqlalchemy import event

    from app.core.db import get_engine

    sub = _create_subscription(client)
    created_at = datetime.fromisoformat(sub["created_at"])
    session = get_session_factory()()
    try:
        invoice = session.scalar(
            select(Invoice).where(
                Invoice.subscription_id == uuid.UUID(sub["id"])
            )
        )
        assert invoice is not None
        invoice.due_date = created_at - timedelta(days=1)
        session.commit()
    finally:
        session.close()

    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        stats = _run_at(created_at)
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert stats["past_due_marked"] == 1
    assert any(
        "for update" in statement.lower()
        and "skip locked" in statement.lower()
        and "subscriptions" in statement.lower()
        for statement in statements
    )

