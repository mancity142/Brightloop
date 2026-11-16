"""Stage D Phase 28 tests: GDPR/DPDP export, erasure, retention.

Integration tests against the real app + Postgres: the export contains
only the subject's own data, erasure anonymizes without destroying the
financial records, sessions die server-side, and the retention job
purges old reset tokens.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core.db import get_session_factory
from app.models.user import PasswordResetToken, User

ADMIN = "admin@example.com"
CUSTOMER = "customer@example.com"
OTHER = "other@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_gdpr_users")


@pytest.fixture()
def _seed_gdpr_users(client: TestClient) -> None:
    from app.core.security import hash_password
    from app.models.user import UserRole

    factory = get_session_factory()
    session = factory()
    try:
        session.add_all(
            [
                User(email=ADMIN, password_hash=hash_password(PASSWORD),
                     full_name="Admin", role=UserRole.admin),
                User(email=CUSTOMER, password_hash=hash_password(PASSWORD),
                     full_name="Customer One", role=UserRole.customer),
                User(email=OTHER, password_hash=hash_password(PASSWORD),
                     full_name="Customer Two", role=UserRole.customer),
            ]
        )
        session.commit()
    finally:
        session.close()


def _login(client: TestClient, email: str) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert resp.status_code == 200


def _user_id(client: TestClient, email: str) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == email
    )["id"]


def _create_subscription(client: TestClient, customer_id: str) -> dict:
    product = client.post("/api/v1/products", json={"name": f"GDPR {uuid4()}"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "GDPR Pro", "interval_unit": "month"},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "USD", "unit_amount_minor": 199_00},
    ).json()
    resp = client.post(
        "/api/v1/subscriptions",
        json={"customer_id": customer_id, "plan_id": plan["id"], "price_id": price["id"]},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #


def test_export_contains_only_own_data(client: TestClient) -> None:
    _login(client, ADMIN)
    customer_id = _user_id(client, CUSTOMER)
    other_id = _user_id(client, OTHER)
    _create_subscription(client, customer_id)
    _create_subscription(client, other_id)

    _login(client, CUSTOMER)
    resp = client.get("/api/v1/me/export")
    assert resp.status_code == 200
    assert "attachment" in resp.headers["content-disposition"]
    data = resp.json()
    assert data["subject"]["email"] == CUSTOMER
    assert len(data["subscriptions"]) == 1
    # The other customer's data must not leak into this export.
    assert other_id not in json.dumps(data)


def test_export_documents_payments_and_refunds(client: TestClient) -> None:
    _login(client, ADMIN)
    customer_id = _user_id(client, CUSTOMER)
    sub = _create_subscription(client, customer_id)
    invoice = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()[0]
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"], "note": "settled"},
    )
    assert resp.status_code == 201, resp.text
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/refunds",
        json={"amount_minor": invoice["total_minor"], "reason": "goodwill"},
    )
    assert resp.status_code == 201, resp.text

    _login(client, CUSTOMER)
    data = client.get("/api/v1/me/export").json()
    assert len(data["payments"]) == 1
    assert len(data["refunds"]) == 1
    assert data["refunds"][0]["reason"] == "goodwill"
    assert data["dunning_attempts"] == []


def test_admin_can_export_any_user_and_customer_cannot(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    other_id = _user_id(client, OTHER)
    resp = client.get(f"/api/v1/admin/users/{other_id}/export")
    assert resp.status_code == 200
    assert resp.json()["subject"]["email"] == OTHER

    _login(client, CUSTOMER)
    resp = client.get(f"/api/v1/admin/users/{other_id}/export")
    assert resp.status_code == 403


def test_admin_user_search_filters_by_substring(client: TestClient) -> None:
    """The seeded dev DB holds thousands of users: q must reach past page 1."""
    _login(client, ADMIN)
    resp = client.get("/api/v1/admin/users", params={"q": "other@example.com"})
    assert resp.status_code == 200
    emails = [u["email"] for u in resp.json()]
    assert OTHER in emails
    assert CUSTOMER not in emails

    resp = client.get("/api/v1/admin/users", params={"q": "no-such-user-xyz"})
    assert resp.status_code == 200
    assert resp.json() == []


# --------------------------------------------------------------------------- #
# Erasure
# --------------------------------------------------------------------------- #


def test_erasure_anonymizes_but_keeps_financial_records(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    customer_id = _user_id(client, CUSTOMER)
    sub = _create_subscription(client, customer_id)
    invoice = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()[0]

    _login(client, CUSTOMER)
    resp = client.post("/api/v1/me/erasure")
    assert resp.status_code == 200
    body = resp.json()
    assert body["sessions_revoked"] is True
    assert body["anonymized_email"] == f"deleted+{customer_id}@erased.example.com"

    # Sessions are dead server-side.
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 401

    factory = get_session_factory()
    session = factory()
    try:
        user = session.get(User, UUID(customer_id))
        assert user is not None
        assert user.email == f"deleted+{customer_id}@erased.example.com"
        assert user.full_name == ""
        assert user.is_active is False
        assert user.password_hash.startswith("!erased:")
        # Financial records survive, pointing at the anonymized user.
        count = session.execute(
            text("SELECT count(*) FROM invoices WHERE customer_id = :cid"),
            {"cid": UUID(customer_id)},
        ).scalar()
        assert int(count) == 1
        assert invoice["number"]
    finally:
        session.close()


def test_erasure_is_refused_twice_and_admin_cannot_erase_admin(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    customer_id = _user_id(client, CUSTOMER)
    admin_id = _user_id(client, ADMIN)

    _login(client, CUSTOMER)
    assert client.post("/api/v1/me/erasure").status_code == 200

    # Already anonymized: a second run is a 409, not a silent double.
    _login(client, ADMIN)
    resp = client.post(f"/api/v1/admin/users/{customer_id}/erasure")
    assert resp.status_code == 409

    resp = client.post(f"/api/v1/admin/users/{admin_id}/erasure")
    # Admins are outside the data-subject erasure flow (policy refusal).
    assert resp.status_code == 400


def test_erasure_deletes_pending_reset_tokens(client: TestClient) -> None:
    _login(client, ADMIN)
    customer_id = UUID(_user_id(client, CUSTOMER))
    resp = client.post("/api/v1/auth/forgot-password", json={"email": CUSTOMER})
    assert resp.status_code == 200

    factory = get_session_factory()
    session = factory()
    try:
        tokens = session.scalars(
            select(PasswordResetToken).where(
                PasswordResetToken.user_id == customer_id
            )
        ).all()
        assert len(tokens) >= 1
    finally:
        session.close()

    _login(client, CUSTOMER)
    assert client.post("/api/v1/me/erasure").status_code == 200

    session = factory()
    try:
        remaining = session.scalars(
            select(PasswordResetToken).where(
                PasswordResetToken.user_id == customer_id
            )
        ).all()
        assert remaining == []
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Retention
# --------------------------------------------------------------------------- #


def test_retention_purges_old_tokens(client: TestClient) -> None:
    from app.services.retention import purge_expired_reset_tokens

    _login(client, ADMIN)
    customer_id = UUID(_user_id(client, CUSTOMER))
    resp = client.post("/api/v1/auth/forgot-password", json={"email": CUSTOMER})
    assert resp.status_code == 200

    factory = get_session_factory()
    session = factory()
    try:
        # Mark the token used 40 days ago (past the 30-day grace window).
        token = session.scalars(
            select(PasswordResetToken).where(
                PasswordResetToken.user_id == customer_id
            )
        ).one()
        token.used_at = datetime.now(UTC) - timedelta(days=40)
        session.commit()

        purged = purge_expired_reset_tokens(session)
        session.commit()
        assert purged == 1
        session.expire_all()
        assert session.get(PasswordResetToken, token.id) is None
    finally:
        session.close()

