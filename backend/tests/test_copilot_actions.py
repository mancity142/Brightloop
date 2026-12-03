"""Phase 67: copilot action proposals, explicit confirmation and audit.

Policy under test: proposing never mutates; confirming executes the existing
service method with the confirming actor's rights and records who decided; a
proposal is single-use and expires; cancelling is inert.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.db import get_session_factory
from app.models.audit import AuditLog
from app.models.copilot_actions import (
    CopilotActionProposal,
    CopilotActionStatus,
)
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    CUSTOMER,
    STAFF,
    _create_subscription,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

PROPOSE = "/api/v1/admin/copilot/actions/propose"
ACTIONS = "/api/v1/admin/copilot/actions"


def _session():
    return get_session_factory()()


def _propose(
    client: TestClient, action: str, subscription_id: str, **extra: object
):
    return client.post(
        PROPOSE,
        json={
            "action": action,
            "arguments": {"subscription_id": subscription_id},
            **extra,
        },
    )


def _subscription(subscription_id: str) -> Subscription:
    session = _session()
    try:
        sub = session.get(Subscription, uuid.UUID(subscription_id))
        assert sub is not None
        return sub
    finally:
        session.close()


def _staff_id() -> uuid.UUID:
    session = _session()
    try:
        user = session.scalar(select(User).where(User.email == STAFF))
        assert user is not None
        return user.id
    finally:
        session.close()


def _invoice_count(client: TestClient, subscription_id: str) -> int:
    response = client.get(
        "/api/v1/invoices", params={"subscription_id": subscription_id}
    )
    assert response.status_code == 200, response.text
    return len(response.json())


def test_actions_require_staff(client: TestClient) -> None:
    assert client.get(ACTIONS).status_code == 401
    assert (
        client.post(
            PROPOSE, json={"action": "pause_subscription", "arguments": {}}
        ).status_code
        == 401
    )
    _login(client, CUSTOMER)
    assert client.get(ACTIONS).status_code == 403
    assert (
        client.post(
            PROPOSE, json={"action": "pause_subscription", "arguments": {}}
        ).status_code
        == 403
    )


def test_propose_pause_is_inert_and_explains_itself(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, STAFF)

    response = _propose(client, "pause_subscription", sub["id"])
    assert response.status_code == 201, response.text
    body = response.json()

    assert body["action"] == "pause_subscription"
    assert body["status"] == "proposed"
    assert body["arguments"] == {"subscription_id": sub["id"]}
    assert body["proposed_by_email"] == STAFF
    assert "active -> paused" in body["summary"]
    assert "can be resumed later" in body["summary"]
    assert datetime.fromisoformat(body["expires_at"]) > datetime.fromisoformat(
        body["proposed_at"]
    )
    # Nothing changed yet.
    assert _subscription(sub["id"]).status == SubscriptionStatus.active


def test_confirm_pauses_and_writes_an_audit_row(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, STAFF)
    proposal = _propose(client, "pause_subscription", sub["id"]).json()

    response = client.post(f"{ACTIONS}/{proposal['id']}/confirm")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["status"] == "confirmed"
    assert body["decided_by_email"] == STAFF
    assert body["result"]["previous_status"] == "active"
    assert body["result"]["status"] == "paused"
    assert _subscription(sub["id"]).status == SubscriptionStatus.paused

    session = _session()
    try:
        audit = session.scalars(
            select(AuditLog).where(
                AuditLog.entity_type == "subscriptions",
                AuditLog.entity_id == sub["id"],
                AuditLog.action == "update",
            )
        ).all()
        all_rows = [
            (r.entity_type, r.entity_id, r.action)
            for r in session.scalars(select(AuditLog)).all()
        ]
    finally:
        session.close()
    assert len(audit) == 1, all_rows
    assert audit[0].actor_id == _staff_id()


def test_a_proposal_can_only_be_confirmed_once(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, STAFF)
    proposal = _propose(client, "pause_subscription", sub["id"]).json()

    first = client.post(f"{ACTIONS}/{proposal['id']}/confirm")
    assert first.status_code == 200, first.text
    second = client.post(f"{ACTIONS}/{proposal['id']}/confirm")
    assert second.status_code == 409, second.text


def test_cancel_is_inert_and_terminal(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, STAFF)
    proposal = _propose(client, "pause_subscription", sub["id"]).json()

    cancelled = client.post(f"{ACTIONS}/{proposal['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert _subscription(sub["id"]).status == SubscriptionStatus.active

    assert client.post(f"{ACTIONS}/{proposal['id']}/confirm").status_code == 409
    assert client.post(f"{ACTIONS}/{proposal['id']}/cancel").status_code == 409


def test_expired_proposal_is_reported_and_cannot_be_confirmed(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    _login(client, STAFF)
    proposal = _propose(client, "pause_subscription", sub["id"]).json()

    session = _session()
    try:
        row = session.get(CopilotActionProposal, uuid.UUID(proposal["id"]))
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    finally:
        session.close()

    listed = client.get(ACTIONS).json()
    expired = next(row for row in listed if row["id"] == proposal["id"])
    assert expired["status"] == "expired"
    # The stored row is not rewritten by a read.
    session = _session()
    try:
        row = session.get(CopilotActionProposal, uuid.UUID(proposal["id"]))
        assert row is not None
        assert row.status == CopilotActionStatus.proposed
    finally:
        session.close()

    assert client.post(f"{ACTIONS}/{proposal['id']}/confirm").status_code == 409
    assert _subscription(sub["id"]).status == SubscriptionStatus.active


def test_invalid_action_arguments_and_targets_are_rejected(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    _login(client, STAFF)

    unknown = _propose(client, "refund_everything", sub["id"])
    assert unknown.status_code == 422, unknown.text

    missing = client.post(
        PROPOSE, json={"action": "pause_subscription", "arguments": {}}
    )
    assert missing.status_code == 422, missing.text

    absent = _propose(client, "pause_subscription", str(uuid.uuid4()))
    assert absent.status_code == 404, absent.text


def test_pause_requires_an_active_subscription(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, STAFF)
    assert (
        client.post(f"/api/v1/subscriptions/{sub['id']}/pause").status_code == 200
    )

    response = _propose(client, "pause_subscription", sub["id"])
    assert response.status_code == 422, response.text


def test_resume_after_pause_returns_the_subscription_to_active(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    _login(client, STAFF)
    assert (
        client.post(f"/api/v1/subscriptions/{sub['id']}/pause").status_code == 200
    )

    proposal = _propose(client, "resume_subscription", sub["id"]).json()
    assert "paused -> active" in proposal["summary"]
    assert "no invoice is issued" in proposal["summary"]

    confirmed = client.post(f"{ACTIONS}/{proposal['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["result"]["status"] == "active"
    assert _subscription(sub["id"]).status == SubscriptionStatus.active


def test_resume_with_elapsed_period_warns_and_issues_an_invoice(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    _login(client, STAFF)
    assert (
        client.post(f"/api/v1/subscriptions/{sub['id']}/pause").status_code == 200
    )
    session = _session()
    try:
        row = session.get(Subscription, uuid.UUID(sub["id"]))
        assert row is not None
        row.current_period_end = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()
    before = _invoice_count(client, sub["id"])

    proposal = _propose(client, "resume_subscription", sub["id"]).json()
    assert "starts a new period and issues an invoice now" in proposal["summary"]

    confirmed = client.post(f"{ACTIONS}/{proposal['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert _invoice_count(client, sub["id"]) == before + 1
