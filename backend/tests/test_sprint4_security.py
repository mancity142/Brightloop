"""Sprint 4 security hardening: strict CSRF origin and database-backed lockout."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.rate_limit import get_rate_limiter
from app.models.audit import AuditLog
from app.models.login_lockout import LoginLockout
from app.services.login_lockout import LoginLockoutService
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    PASSWORD,
    STAFF,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

T0 = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def _rows() -> list[LoginLockout]:
    session = get_session_factory()()
    try:
        return list(session.scalars(select(LoginLockout)))
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Strict CSRF
# --------------------------------------------------------------------------- #


def test_cookie_state_change_without_origin_or_referer_is_rejected(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    # TestClient normally sends Origin; strip both pieces of origin evidence.
    none = client.post(
        "/api/v1/products",
        json={"name": "NoOrigin"},
        headers={"Origin": "", "Referer": ""},
    )
    assert none.status_code == 403
    assert none.json()["code"] == "csrf_origin_rejected"
    assert client.get("/api/v1/products").json() == []

    # A same-origin Referer is accepted when Origin is absent.
    referer_ok = client.post(
        "/api/v1/products",
        json={"name": "ByReferer"},
        headers={"Origin": "", "Referer": "http://testserver/admin/products"},
    )
    assert referer_ok.status_code == 201, referer_ok.text

    # A cross-site Referer is rejected just like a cross-site Origin.
    referer_bad = client.post(
        "/api/v1/products",
        json={"name": "EvilReferer"},
        headers={"Origin": "", "Referer": "https://evil.example/form"},
    )
    assert referer_bad.status_code == 403
    assert referer_bad.json()["code"] == "csrf_origin_rejected"

    # Safe methods never need an origin.
    listing = client.get("/api/v1/products", headers={"Origin": "", "Referer": ""})
    assert listing.status_code == 200


def test_unauthenticated_requests_are_not_origin_gated(
    client: TestClient,
) -> None:
    # No session cookie: login (or registration) with no Origin header is
    # allowed. Only cookie-authenticated state changes need origin evidence.
    login = client.post(
        "/api/v1/auth/login",
        json={"email": ADMIN, "password": PASSWORD},
        headers={"Origin": "", "Referer": ""},
    )
    assert login.status_code == 200, login.text
    assert client.post("/api/v1/auth/logout").status_code == 204
    # Logged out (no cookie): an unsafe request without Origin reaches auth
    # and fails with 401, not the CSRF 403.
    anonymous = client.post(
        "/api/v1/products",
        json={"name": "Anonymous"},
        headers={"Origin": "", "Referer": ""},
    )
    assert anonymous.status_code == 401


# --------------------------------------------------------------------------- #
# Database-backed lockout
# --------------------------------------------------------------------------- #


def test_lockout_persists_across_limiter_reset_and_is_audited(
    client: TestClient,
) -> None:
    for _ in range(5):
        bad = client.post(
            "/api/v1/auth/login",
            json={"email": STAFF, "password": "wrong-password"},
        )
        assert bad.status_code == 401

    rows = _rows()
    assert len(rows) == 1
    row = rows[0]
    assert row.email == STAFF.lower()
    assert row.failed_attempts == 5
    assert row.locked_until is not None
    locked_until = row.locked_until
    assert locked_until > row.window_started_at

    # Wipe process memory (simulating a restart / another replica): the lock
    # is still there because it lives in Postgres.
    get_rate_limiter().reset()
    still_locked = client.post(
        "/api/v1/auth/login", json={"email": STAFF, "password": PASSWORD}
    )
    assert still_locked.status_code == 429
    assert "temporarily locked" in still_locked.text
    details = still_locked.json()["error"]["details"]
    assert details["retry_after_seconds"] > 0
    assert details["retry_after_seconds"] <= get_settings().login_lockout_seconds

    # The lockout row and its transitions are in the audit log.
    session = get_session_factory()()
    try:
        audits = list(
            session.scalars(
                select(AuditLog)
                .where(AuditLog.entity_type == "login_lockouts")
                .order_by(AuditLog.occurred_at, AuditLog.id)
            )
        )
    finally:
        session.close()
    assert any(entry.action == "update" for entry in audits)
    assert audits[-1].after_state["locked_until"] is not None

    # Emails are tracked case-insensitively: a different casing is the same key
    # and does not create a second row.
    upper = client.post(
        "/api/v1/auth/login",
        json={"email": STAFF.upper(), "password": PASSWORD},
    )
    assert upper.status_code == 429
    assert len(_rows()) == 1


def test_successful_login_clears_failed_attempts(client: TestClient) -> None:
    for _ in range(3):
        bad = client.post(
            "/api/v1/auth/login",
            json={"email": STAFF, "password": "wrong-password"},
        )
        assert bad.status_code == 401
    assert _rows()[0].failed_attempts == 3

    ok = client.post(
        "/api/v1/auth/login", json={"email": STAFF, "password": PASSWORD}
    )
    assert ok.status_code == 200, ok.text
    assert _rows() == []

    # A fresh sequence starts from zero; four more failures do not lock.
    get_rate_limiter().reset()
    client.post("/api/v1/auth/logout")
    for _ in range(4):
        bad = client.post(
            "/api/v1/auth/login",
            json={"email": STAFF, "password": "wrong-password"},
        )
        assert bad.status_code == 401
    get_rate_limiter().reset()
    still_ok = client.post(
        "/api/v1/auth/login", json={"email": STAFF, "password": PASSWORD}
    )
    assert still_ok.status_code == 200, still_ok.text


def test_lockout_service_window_expiry_and_recovery(client: TestClient) -> None:
    clock = {"now": T0}

    def now() -> datetime:
        return clock["now"]

    service = LoginLockoutService(now=now)
    email = "expiry@example.com"

    for expected in range(1, 5):
        state = service.record_failure(email)
        assert state.locked is False
        assert state.failed_attempts == expected
        assert state.retry_after_seconds is None
        clock["now"] += timedelta(seconds=10)

    # Fifth failure (within the window) locks for one full lock window.
    state = service.record_failure(email)
    assert state.locked is True
    assert state.failed_attempts == 5
    assert state.retry_after_seconds == 900
    assert service.state(email).locked is True
    assert service.state("EXPIRY@example.com ").locked is True

    clock["now"] += timedelta(seconds=899)
    nearly = service.state(email)
    assert nearly.locked is True
    assert nearly.retry_after_seconds == 1

    # Lock expires on its own; the next failure starts a fresh count.
    clock["now"] += timedelta(seconds=1)
    assert service.state(email).locked is False
    assert service.state(email).failed_attempts == 0
    after = service.record_failure(email)
    assert after.locked is False
    assert after.failed_attempts == 1

    # Failures spread beyond the window reset the count.
    clock["now"] += timedelta(seconds=901)
    spread = service.record_failure(email)
    assert spread.failed_attempts == 1
    assert spread.locked is False

    # Clearing removes the row entirely.
    service.clear(email)
    assert service.state(email).failed_attempts == 0
    assert all(row.email != email for row in _rows())


def test_lockout_service_tracks_unknown_emails_identically(
    client: TestClient,
) -> None:
    service = LoginLockoutService()
    for _ in range(4):
        state = service.record_failure("nobody@example.com")
        assert state.locked is False
    state = service.record_failure("nobody@example.com")
    assert state.locked is True
    # The lock response for a real and an unknown email is identical, so the
    # lockout does not reveal whether the account exists.
    unknown = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": PASSWORD},
    )
    assert unknown.status_code == 429
    assert "temporarily locked" in unknown.text


def test_clear_is_a_noop_when_no_row_exists(client: TestClient) -> None:
    LoginLockoutService().clear(CUSTOMER)
    assert _rows() == []
    assert LoginLockoutService().state(CUSTOMER).failed_attempts == 0
