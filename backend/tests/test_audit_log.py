"""Phase 59 tests: the append-only audit log.

The audit trail is database-enforced, so these tests exercise it through the
same paths production uses: authenticated API writes, signed gateway webhooks,
the worker cycle, and direct SQL. They assert the three guarantees the phase
promised:

1. ``audit_logs`` rejects UPDATE/DELETE/TRUNCATE (trigger-enforced).
2. Actor/correlation are captured transaction-locally, with before/after
   JSONB snapshots, for API, webhook and worker writes.
3. ``GET /admin/audit-logs`` is admin-only and cursor-paginated/filterable.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.audit import AuditLog
from app.models.catalog import Product
from app.models.subscriptions import Subscription
from app.models.user import User, UserRole
from app.services.audit_context import set_audit_context
from app.worker import run_once

ADMIN = "admin@example.com"
STAFF = "staff@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_users")


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #


@pytest.fixture()
def _seed_users(client: TestClient) -> None:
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
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text


def _user_id(client: TestClient, email: str) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == email
    )["id"]


def _catalog(client: TestClient) -> dict[str, str]:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": "month"},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 999_00},
    ).json()
    return {"plan_id": plan["id"], "price_id": price["id"]}


def _subscription(client: TestClient) -> dict:
    catalog = _catalog(client)
    body = {
        "customer_id": _user_id(client, CUSTOMER),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
    }
    resp = client.post("/api/v1/subscriptions", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _invoice(client: TestClient, sub_id: str) -> dict:
    invoices = client.get("/api/v1/invoices", params={"subscription_id": sub_id}).json()
    assert len(invoices) == 1
    return invoices[0]


def _sign(payload: dict, timestamp: str) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signed = f"{timestamp}.".encode() + raw
    return hmac.new(
        get_settings().payment_webhook_secret.encode(), signed, hashlib.sha256
    ).hexdigest()


def _send_webhook(client: TestClient, payload: dict):
    timestamp = str(int(time.time()))
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return client.post(
        "/webhooks/mock",
        content=raw,
        headers={
            "X-Signature": _sign(payload, timestamp),
            "X-Webhook-Timestamp": timestamp,
        },
    )


def _audit_rows(
    *,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    correlation_id: str | None = None,
) -> list[AuditLog]:
    session = get_session_factory()()
    try:
        stmt = select(AuditLog).order_by(AuditLog.id)
        if entity_type is not None:
            stmt = stmt.where(AuditLog.entity_type == entity_type)
        if entity_id is not None:
            stmt = stmt.where(AuditLog.entity_id == entity_id)
        if action is not None:
            stmt = stmt.where(AuditLog.action == action)
        if correlation_id is not None:
            stmt = stmt.where(AuditLog.correlation_id == correlation_id)
        return list(session.scalars(stmt))
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# API writes: actor + before/after snapshots
# --------------------------------------------------------------------------- #


def test_manual_payment_audits_actor_and_snapshots(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])

    _login(client, STAFF)
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": 50_000, "note": "bank transfer"},
    )
    assert resp.status_code == 201, resp.text
    payment_id = resp.json()["id"]

    payment_rows = _audit_rows(entity_type="payments", entity_id=payment_id)
    assert len(payment_rows) == 1
    inserted = payment_rows[0]
    assert inserted.action == "insert"
    assert inserted.source == "api"
    assert inserted.actor_role == "staff"
    assert inserted.actor_id is not None
    assert inserted.correlation_id is not None
    assert inserted.request_id == inserted.correlation_id
    assert inserted.before_state is None
    assert inserted.after_state is not None
    assert inserted.after_state["amount_minor"] == 50_000
    assert inserted.after_state["gateway"] == "manual"

    # The invoice update is captured too, with both sides of the change.
    invoice_updates = [
        row
        for row in _audit_rows(entity_type="invoices", entity_id=invoice["id"])
        if row.action == "update"
    ]
    assert invoice_updates
    applied = invoice_updates[-1]
    assert applied.actor_role == "staff"
    assert applied.before_state is not None
    assert applied.after_state is not None
    assert applied.before_state["amount_paid_minor"] == 0
    assert applied.after_state["amount_paid_minor"] == 50_000


def test_refund_audits_actor(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])

    _login(client, STAFF)
    payment = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments", json={"amount_minor": 999_00}
    )
    assert payment.status_code == 201, payment.text

    refund = client.post(
        f"/api/v1/invoices/{invoice['id']}/refunds",
        json={"amount_minor": 10_000, "reason": "goodwill"},
    )
    assert refund.status_code == 201, refund.text
    refund_id = refund.json()[0]["id"]

    rows = _audit_rows(entity_type="refunds", entity_id=refund_id)
    assert len(rows) == 1
    assert rows[0].action == "insert"
    assert rows[0].source == "api"
    assert rows[0].actor_role == "staff"
    assert rows[0].after_state is not None
    assert rows[0].after_state["amount_minor"] == 10_000


def test_subscription_cancel_audits_transition(client: TestClient) -> None:
    sub = _subscription(client)

    _login(client, STAFF)
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel",
        json={"at_period_end": True, "reason": "customer request"},
    )
    assert resp.status_code == 200, resp.text

    updates = [
        row
        for row in _audit_rows(entity_type="subscriptions", entity_id=sub["id"])
        if row.action == "update"
    ]
    assert updates
    scheduled = updates[-1]
    assert scheduled.actor_role == "staff"
    assert scheduled.before_state is not None
    assert scheduled.after_state is not None
    assert scheduled.before_state["cancel_at_period_end"] is False
    assert scheduled.after_state["cancel_at_period_end"] is True


def test_catalog_update_audits_change(client: TestClient) -> None:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Original"}).json()
    resp = client.patch(
        f"/api/v1/products/{product['id']}", json={"name": "Renamed"}
    )
    assert resp.status_code == 200, resp.text

    updates = [
        row
        for row in _audit_rows(entity_type="products", entity_id=product["id"])
        if row.action == "update"
    ]
    assert len(updates) == 1
    assert updates[0].actor_role == "admin"
    assert updates[0].before_state is not None
    assert updates[0].after_state is not None
    assert updates[0].before_state["name"] == "Original"
    assert updates[0].after_state["name"] == "Renamed"


# --------------------------------------------------------------------------- #
# Admin-only read API: RBAC, filters, keyset pagination
# --------------------------------------------------------------------------- #


def test_audit_endpoint_requires_admin(client: TestClient) -> None:
    client.post("/api/v1/auth/logout")
    assert client.get("/api/v1/admin/audit-logs").status_code == 401

    _login(client, STAFF)
    assert client.get("/api/v1/admin/audit-logs").status_code == 403

    _login(client, ADMIN)
    resp = client.get("/api/v1/admin/audit-logs")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"items", "next_cursor"}


def test_audit_filters_and_cursor_pagination(client: TestClient) -> None:
    _login(client, ADMIN)
    admin_id = _user_id(client, ADMIN)
    product_ids = [
        client.post("/api/v1/products", json={"name": f"P{i}"}).json()["id"]
        for i in range(5)
    ]

    # entity_type filter + keyset walk (newest first, no duplicates/skips).
    seen: list[dict] = []
    cursor: str | None = None
    while True:
        params: dict[str, str | int] = {"entity_type": "products", "limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        page = client.get("/api/v1/admin/audit-logs", params=params)
        assert page.status_code == 200, page.text
        body = page.json()
        assert all(item["entity_type"] == "products" for item in body["items"])
        seen.extend(body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 5
    assert len({item["id"] for item in seen}) == 5
    ids = [item["id"] for item in seen]
    assert ids == sorted(ids, reverse=True)

    # entity_id filter.
    one = client.get(
        "/api/v1/admin/audit-logs", params={"entity_id": product_ids[0]}
    ).json()
    assert one["items"]
    assert {item["entity_id"] for item in one["items"]} == {product_ids[0]}

    # actor accepts the UUID or the role.
    by_id = client.get("/api/v1/admin/audit-logs", params={"actor": admin_id}).json()
    assert by_id["items"]
    assert all(item["actor_id"] == admin_id for item in by_id["items"])
    by_role = client.get("/api/v1/admin/audit-logs", params={"actor": "admin"}).json()
    assert by_role["items"]
    assert all(item["actor_role"] == "admin" for item in by_role["items"])

    # A tampered cursor is an application validation error, not a 500.
    bad_cursor = client.get(
        "/api/v1/admin/audit-logs", params={"cursor": "not-a-cursor"}
    )
    assert bad_cursor.status_code == 400
    assert bad_cursor.json()["error"]["code"] == "validation_error"


def test_audit_log_detail_by_id(client: TestClient) -> None:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Detail"}).json()
    row = _audit_rows(entity_type="products", entity_id=product["id"])[0]

    resp = client.get(f"/api/v1/admin/audit-logs/{row.id}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == row.id
    assert resp.json()["entity_id"] == product["id"]


# --------------------------------------------------------------------------- #
# DB-enforced immutability + transaction coupling
# --------------------------------------------------------------------------- #


def test_audit_log_rejects_update_delete_and_truncate(client: TestClient) -> None:
    _login(client, ADMIN)
    client.post("/api/v1/products", json={"name": "Immutable"})

    session = get_session_factory()()
    try:
        log_id = session.scalar(select(AuditLog.id).order_by(AuditLog.id.desc()))
        assert log_id is not None

        with pytest.raises(DBAPIError, match="append-only"):
            session.execute(
                text("UPDATE audit_logs SET source = 'tampered' WHERE id = :id"),
                {"id": log_id},
            )
        session.rollback()

        with pytest.raises(DBAPIError, match="append-only"):
            session.execute(
                text("DELETE FROM audit_logs WHERE id = :id"), {"id": log_id}
            )
        session.rollback()

        with pytest.raises(DBAPIError, match="append-only"):
            session.execute(text("TRUNCATE audit_logs"))
        session.rollback()

        # The row survived every attempt.
        assert session.scalar(select(AuditLog.id).where(AuditLog.id == log_id)) == log_id
    finally:
        session.close()


def test_rolled_back_write_leaves_no_audit_row(client: TestClient) -> None:
    marker = "rollback-test-59"
    session = get_session_factory()()
    try:
        set_audit_context(session, source="system", correlation_id=marker)
        session.add(Product(name="Ghost"))
        session.flush()
        # The trigger wrote the row inside the uncommitted transaction...
        assert (
            session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.correlation_id == marker)
            )
            == 1
        )
        session.rollback()
    finally:
        session.close()

    # ...and rollback removed it with the business change.
    assert _audit_rows(correlation_id=marker) == []


def test_idempotent_replay_does_not_duplicate_audit(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, STAFF)

    url = f"/api/v1/invoices/{invoice['id']}/payments"
    headers = {"Idempotency-Key": "audit-replay-59"}
    body = {"amount_minor": 50_000}
    first = client.post(url, json=body, headers=headers)
    second = client.post(url, json=body, headers=headers)

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert second.headers.get("Idempotency-Replayed") == "true"

    inserts = [
        row
        for row in _audit_rows(entity_type="payments")
        if row.action == "insert"
    ]
    assert len(inserts) == 1


# --------------------------------------------------------------------------- #
# Non-API sources: webhooks and the worker
# --------------------------------------------------------------------------- #


def test_webhook_changes_are_tagged_webhook(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])

    _login(client, CUSTOMER)
    checkout = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"}
    ).json()
    payment_id = checkout["payment"]["id"]

    resp = _send_webhook(
        client,
        {
            "gateway_payment_id": checkout["payment"]["gateway_payment_id"],
            "amount_minor": 999_00,
            "status": "succeeded",
        },
    )
    assert resp.status_code == 200, resp.text

    updates = [
        row
        for row in _audit_rows(entity_type="payments", entity_id=payment_id)
        if row.action == "update"
    ]
    assert updates
    applied = updates[-1]
    assert applied.source == "webhook"
    assert applied.actor_id is None
    assert applied.actor_role is None
    assert applied.correlation_id is not None
    assert applied.before_state is not None
    assert applied.after_state is not None
    assert applied.before_state["status"] == "pending"
    assert applied.after_state["status"] == "succeeded"


def test_worker_changes_are_tagged_worker(client: TestClient) -> None:
    sub = _subscription(client)

    # Move the paid period into the past so the next cycle renews it.
    factory = get_session_factory()
    session = factory()
    try:
        subscription = session.get(Subscription, UUID(sub["id"]))
        assert subscription is not None
        subscription.current_period_end = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()

    run_once()

    rows = [
        row
        for row in _audit_rows(entity_type="invoices", action="insert")
        if row.source == "worker"
    ]
    assert rows
    assert all(row.correlation_id is not None for row in rows)
    assert all(
        row.correlation_id is not None and row.correlation_id.startswith("worker_")
        for row in rows
    )
    assert all(row.actor_id is None and row.actor_role is None for row in rows)
