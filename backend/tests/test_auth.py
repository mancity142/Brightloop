"""Phase 1 tests: auth flows, password policy, reset tokens, RBAC, rate limits."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.user import PasswordResetToken, User, UserRole

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def register(client: TestClient, email: str, password: str = "Str0ng!Pass",
            full_name: str = "Test User"):
    return client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )


def login(client: TestClient, email: str, password: str = "Str0ng!Pass"):
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def make_admin(email: str = "admin@example.com") -> None:
    factory = get_session_factory()
    session = factory()
    try:
        session.add(
            User(
                email=email,
                password_hash=hash_password("Str0ng!Pass"),
                full_name="Admin",
                role=UserRole.admin,
            )
        )
        session.commit()
    finally:
        session.close()


@pytest.fixture()
def admin_client(client: TestClient) -> TestClient:
    make_admin()
    resp = login(client, "admin@example.com")
    assert resp.status_code == 200, resp.text
    return client


# --------------------------------------------------------------------------- #
# Registration & password policy
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "password",
    [
        "Sh0rt!a",        # too short
        "alllowercase1!",  # no uppercase
        "ALLUPPERCASE1!",  # no lowercase
        "NoSpecial123A",   # no special character
    ],
)
def test_register_rejects_weak_passwords(client: TestClient, password: str) -> None:
    resp = register(client, "weak@example.com", password=password)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "validation_error"


def test_register_rejects_duplicate_email(client: TestClient) -> None:
    assert register(client, "dup@example.com").status_code == 201
    resp = register(client, "DUP@example.com")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "conflict"


def test_register_creates_customer(client: TestClient) -> None:
    resp = register(client, "new@example.com")
    assert resp.status_code == 201
    body = resp.json()
    assert body["role"] == "customer"
    assert body["email"] == "new@example.com"
    assert "password" not in body and "password_hash" not in body


# --------------------------------------------------------------------------- #
# Login / logout / me
# --------------------------------------------------------------------------- #


def test_login_sets_httponly_cookie(client: TestClient) -> None:
    register(client, "login@example.com")
    resp = login(client, "login@example.com")
    assert resp.status_code == 200
    assert "bl_session" in resp.cookies
    cookie_header = resp.headers["set-cookie"]
    assert "httponly" in cookie_header.lower()


def test_login_generic_error_for_wrong_password_and_unknown_email(client: TestClient) -> None:
    register(client, "known@example.com")
    wrong_pw = login(client, "known@example.com", password="Wrong!Pass1")
    unknown = login(client, "ghost@example.com")
    assert wrong_pw.status_code == unknown.status_code == 401
    assert wrong_pw.json()["error"]["message"] == unknown.json()["error"]["message"]


def test_me_requires_auth(client: TestClient) -> None:
    assert client.get("/api/v1/auth/me").status_code == 401


def test_me_returns_current_user(client: TestClient) -> None:
    register(client, "me@example.com")
    assert login(client, "me@example.com").status_code == 200
    resp = client.get("/api/v1/auth/me")
    assert resp.status_code == 200
    assert resp.json()["email"] == "me@example.com"


def test_logout_clears_cookie(client: TestClient) -> None:
    register(client, "out@example.com")
    login(client, "out@example.com")
    resp = client.post("/api/v1/auth/logout")
    assert resp.status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401


def test_tampered_cookie_rejected(client: TestClient) -> None:
    register(client, "tamper@example.com")
    login(client, "tamper@example.com")
    client.cookies.set("bl_session", "not-a-jwt")
    resp = client.get("/api/v1/auth/me")
    assert resp.status_code == 401


# --------------------------------------------------------------------------- #
# Password reset flow
# --------------------------------------------------------------------------- #


def _sent_reset_token(sender, email: str) -> str:
    """Extract the raw token from the captured test email."""
    assert sender.sent, "expected a password reset email"
    body = sender.sent[-1]["body"]
    link = next(line for line in body.splitlines() if "?token=" in line)
    return link.split("token=")[1].strip()


def test_forgot_password_never_reveals_account_existence(
    client: TestClient, email_sender
) -> None:
    register(client, "resetme@example.com")
    known = client.post("/api/v1/auth/forgot-password", json={"email": "resetme@example.com"})
    unknown = client.post("/api/v1/auth/forgot-password", json={"email": "noone@example.com"})
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
    assert len(email_sender.sent) == 1
    assert email_sender.sent[0]["to"] == "resetme@example.com"


def test_reset_password_success_then_single_use(client: TestClient, email_sender) -> None:
    register(client, "reuse@example.com")
    client.post("/api/v1/auth/forgot-password", json={"email": "reuse@example.com"})
    token = _sent_reset_token(email_sender, "reuse@example.com")

    ok = client.post("/api/v1/auth/reset-password", json={"token": token, "password": "N3w!Passw"})
    assert ok.status_code == 200

    # Old password no longer works; new one does.
    assert login(client, "reuse@example.com").status_code == 401
    assert login(client, "reuse@example.com", password="N3w!Passw").status_code == 200

    # The same token cannot be claimed twice.
    second = client.post(
        "/api/v1/auth/reset-password", json={"token": token, "password": "Agn!Pass1"}
    )
    assert second.status_code == 400


def test_reset_password_rejects_expired_token(client: TestClient, email_sender) -> None:
    register(client, "expire@example.com")
    client.post("/api/v1/auth/forgot-password", json={"email": "expire@example.com"})
    token = _sent_reset_token(email_sender, "expire@example.com")

    factory = get_session_factory()
    session = factory()
    try:
        past = datetime.now(UTC) - timedelta(minutes=1)
        session.execute(
            update(PasswordResetToken).values(expires_at=past)
        )
        session.commit()
    finally:
        session.close()

    resp = client.post(
        "/api/v1/auth/reset-password", json={"token": token, "password": "N3w!Passw"}
    )
    assert resp.status_code == 400


def test_reset_password_rejects_unknown_token_and_weak_password(client: TestClient) -> None:
    unknown = client.post(
        "/api/v1/auth/reset-password", json={"token": "x" * 30, "password": "N3w!Passw"}
    )
    assert unknown.status_code == 400

    register(client, "weakpw@example.com")
    client.post("/api/v1/auth/forgot-password", json={"email": "weakpw@example.com"})
    # Weak new password is rejected before the token is claimed.
    # (Uses a fabricated token; must not crash.)
    resp = client.post(
        "/api/v1/auth/reset-password", json={"token": "y" * 30, "password": "weak"}
    )
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# RBAC: admin-only user management
# --------------------------------------------------------------------------- #


def test_admin_can_create_staff_and_list_users(admin_client: TestClient) -> None:
    resp = admin_client.post(
        "/api/v1/admin/users",
        json={"email": "staff@example.com", "password": "Str0ng!Pass", "full_name": "Staffer",
              "role": "staff"},
    )
    assert resp.status_code == 201
    assert resp.json()["role"] == "staff"

    listing = admin_client.get("/api/v1/admin/users")
    assert listing.status_code == 200
    emails = [u["email"] for u in listing.json()]
    assert "staff@example.com" in emails


def test_admin_cannot_create_admin_role(admin_client: TestClient) -> None:
    resp = admin_client.post(
        "/api/v1/admin/users",
        json={"email": "admin2@example.com", "password": "Str0ng!Pass", "full_name": "X",
              "role": "admin"},
    )
    assert resp.status_code == 422  # schema-level rejection


def test_staff_and_customer_cannot_manage_users(client: TestClient) -> None:
    register(client, "cust@example.com")
    login(client, "cust@example.com")
    resp = client.post(
        "/api/v1/admin/users",
        json={"email": "s@example.com", "password": "Str0ng!Pass", "full_name": "S",
              "role": "staff"},
    )
    assert resp.status_code == 403
    assert client.get("/api/v1/admin/users").status_code == 403


def test_admin_endpoints_require_auth(client: TestClient) -> None:
    assert client.get("/api/v1/admin/users").status_code == 401
    assert (
        client.post(
            "/api/v1/admin/users",
            json={"email": "a@example.com", "password": "Str0ng!Pass", "full_name": "A",
                  "role": "staff"},
        ).status_code
        == 401
    )


# --------------------------------------------------------------------------- #
# Rate limiting
# --------------------------------------------------------------------------- #


def test_login_rate_limited(client: TestClient) -> None:
    register(client, "rl@example.com")
    for i in range(5):
        resp = login(client, "rl@example.com", password=f"Bad!Pass{i}")
        assert resp.status_code == 401
    sixth = login(client, "rl@example.com")
    assert sixth.status_code == 429
    assert sixth.json()["error"]["code"] == "rate_limited"
    assert "retry_after_seconds" in sixth.json()["error"]["details"]


def test_register_rate_limited(client: TestClient) -> None:
    # Phase 18: account creation is rate limited per IP (argon2 is CPU-heavy).
    for i in range(5):
        resp = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"reg-lim-{i}@example.com",
                "password": "Str0ng!Pass",
                "full_name": "Rate Limited",
            },
        )
        assert resp.status_code == 201
    sixth = client.post(
        "/api/v1/auth/register",
        json={
            "email": "reg-lim-6@example.com",
            "password": "Str0ng!Pass",
            "full_name": "Rate Limited",
        },
    )
    assert sixth.status_code == 429
    assert sixth.json()["error"]["code"] == "rate_limited"
    assert "retry_after_seconds" in sixth.json()["error"]["details"]


def test_forgot_password_rate_limited(client: TestClient) -> None:
    for _ in range(3):
        assert client.post(
            "/api/v1/auth/forgot-password", json={"email": "flood@example.com"}
        ).status_code == 200
    resp = client.post("/api/v1/auth/forgot-password", json={"email": "flood@example.com"})
    assert resp.status_code == 429
