"""Stage E Phase 36 tests: consent ledger.

Append-only grant/withdraw events, current state per type, registration
implies terms consent, the admin audit view, and the consent section in
the GDPR export.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.user import User, UserRole

ADMIN = "admin@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_consent_users")


@pytest.fixture()
def _seed_consent_users(client: TestClient) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        session.add_all(
            [
                User(email=ADMIN, password_hash=hash_password(PASSWORD),
                     full_name="Admin", role=UserRole.admin),
                User(email=CUSTOMER, password_hash=hash_password(PASSWORD),
                     full_name="Customer One", role=UserRole.customer),
            ]
        )
        session.commit()
    finally:
        session.close()


def _login(client: TestClient, email: str) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200


def test_registration_records_terms_consent(client: TestClient) -> None:
    email = "consent-reg@example.com"
    resp = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": PASSWORD, "full_name": "Reg User"},
    )
    assert resp.status_code == 201

    _login(client, email)
    state = client.get("/api/v1/me/consents").json()
    assert {row["consent_type"]: row for row in state}["terms"]["granted"] is True
    # No history yet for the other type: reads as never granted.
    marketing = next(row for row in state if row["consent_type"] == "marketing_email")
    assert marketing["granted"] is False
    assert marketing["updated_at"] is None


def test_record_and_current_state_reflects_newest_event(client: TestClient) -> None:
    _login(client, CUSTOMER)

    # Grant marketing consent.
    resp = client.post(
        "/api/v1/me/consents",
        json={"consent_type": "marketing_email", "granted": True},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["granted"] is True

    # Withdraw it: the newest event wins.
    resp = client.post(
        "/api/v1/me/consents",
        json={"consent_type": "marketing_email", "granted": False},
    )
    assert resp.status_code == 201
    assert resp.json()["granted"] is False

    state = client.get("/api/v1/me/consents").json()
    marketing = next(row for row in state if row["consent_type"] == "marketing_email")
    assert marketing["granted"] is False
    assert marketing["updated_at"] is not None


def test_unknown_consent_type_is_rejected(client: TestClient) -> None:
    _login(client, CUSTOMER)
    resp = client.post(
        "/api/v1/me/consents",
        json={"consent_type": "telepathy", "granted": True},
    )
    assert resp.status_code == 422  # schema enum rejects it


def test_admin_can_read_full_history_and_export_contains_consents(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    # Find the customer id via the admin users search.
    users = client.get("/api/v1/admin/users", params={"q": CUSTOMER}).json()
    assert len(users) == 1
    customer_id = users[0]["id"]

    # Seed two events as the customer.
    _login(client, CUSTOMER)
    for granted in (True, False):
        resp = client.post(
            "/api/v1/me/consents",
            json={"consent_type": "marketing_email", "granted": granted},
        )
        assert resp.status_code == 201

    _login(client, ADMIN)
    history = client.get(f"/api/v1/admin/users/{customer_id}/consents").json()
    assert [row["granted"] for row in history] == [False, True]  # newest first
    assert all(row["source"] == "self_service" for row in history)

    # The GDPR export includes the consent history section.
    export = client.get(f"/api/v1/admin/users/{customer_id}/export").json()
    assert len(export["consents"]) == 2
    assert export["consents"][0]["consent_type"] == "marketing_email"

    # Customers cannot read someone else's history.
    _login(client, CUSTOMER)
    resp = client.get(f"/api/v1/admin/users/{customer_id}/consents")
    assert resp.status_code == 403


def test_history_ordering_is_deterministic_on_timestamp_ties(
    client: TestClient,
) -> None:
    """Regression for CI #16: two events sub-millisecond apart can share a
    created_at, and the old random-UUID tiebreak ordered them arbitrarily
    (observed as [True, False] instead of newest-first on GitHub's runner).
    The monotonic insertion seq breaks ties deterministically."""
    from app.core.db import get_session_factory
    from app.models.consents import Consent, ConsentType

    _login(client, ADMIN)
    users = client.get("/api/v1/admin/users", params={"q": CUSTOMER}).json()
    customer_id = users[0]["id"]

    # Two rows with an IDENTICAL created_at, inserted in order True, False.
    same_ts = datetime(2026, 11, 16, 12, 0, 0, tzinfo=UTC)
    factory = get_session_factory()
    session = factory()
    try:
        session.add_all(
            [
                Consent(
                    user_id=UUID(customer_id),
                    consent_type=ConsentType.marketing_email,
                    granted=True,
                    source="self_service",
                    created_at=same_ts,
                ),
                Consent(
                    user_id=UUID(customer_id),
                    consent_type=ConsentType.marketing_email,
                    granted=False,
                    source="self_service",
                    created_at=same_ts,
                ),
            ]
        )
        session.commit()
    finally:
        session.close()

    history = client.get(f"/api/v1/admin/users/{customer_id}/consents").json()
    assert [row["granted"] for row in history] == [False, True]  # newest first


def test_consents_survive_erasure(client: TestClient) -> None:
    """Erasure anonymizes the user but the consent proof must remain."""
    _login(client, ADMIN)
    users = client.get("/api/v1/admin/users", params={"q": CUSTOMER}).json()
    customer_id = users[0]["id"]

    _login(client, CUSTOMER)
    resp = client.post(
        "/api/v1/me/consents",
        json={"consent_type": "marketing_email", "granted": True},
    )
    assert resp.status_code == 201
    assert client.post("/api/v1/me/erasure").status_code == 200

    _login(client, ADMIN)
    history = client.get(f"/api/v1/admin/users/{customer_id}/consents").json()
    assert len(history) >= 1
    assert all(row["granted"] for row in history if row["source"] == "self_service")


def test_gdpr_export_includes_dunning_attempts(
    client: TestClient,
) -> None:
    """Regression: the dunning kind column used a raw String, so loaded rows
    were plain strings and the export crashed on ``.value`` for any customer
    with dunning attempts. The column is now a native_enum=False Enum."""
    from uuid import uuid4

    from app.core.db import get_session_factory
    from app.models.dunning import DunningAttempt, DunningKind

    _login(client, ADMIN)
    users = client.get("/api/v1/admin/users", params={"q": CUSTOMER}).json()
    customer_id = users[0]["id"]

    # Create a subscription via the API: the billing engine issues invoice #1.
    product = client.post("/api/v1/products", json={"name": f"Consent {uuid4()}"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Consent Pro", "interval_unit": "month"},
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
    invoice = client.get(
        "/api/v1/invoices", params={"subscription_id": resp.json()["id"]}
    ).json()[0]

    # Plant a dunning attempt directly (kind stored as the enum).
    factory = get_session_factory()
    session = factory()
    try:
        session.add(
            DunningAttempt(
                invoice_id=invoice["id"],
                customer_id=customer_id,
                attempt_number=1,
                kind=DunningKind.reminder,
                email_queued=False,
            )
        )
        session.commit()
    finally:
        session.close()

    export = client.get(f"/api/v1/admin/users/{customer_id}/export")
    assert export.status_code == 200, export.text
    kinds = [row["kind"] for row in export.json()["dunning_attempts"]]
    assert kinds == ["reminder"]
