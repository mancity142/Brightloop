"""Session revocation (Phase 20, DECISIONS-032): logout denylists ``jti``;
password reset denylists everything issued before the reset; store outage
fails open.

Unit tests run against fakeredis (no live Redis); integration tests go
through the real app and Postgres.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import fakeredis
import jwt as jwt_lib
import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.session_revocation import (
    InProcessRevocationStore,
    RedisRevocationStore,
    set_revocation_store,
)
from tests.test_auth import login, register


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class BrokenClient:
    """A Redis client whose every call raises (store outage)."""

    def exists(self, *args: Any, **kwargs: Any) -> int:
        raise RedisConnectionError("connection refused")

    def get(self, *args: Any, **kwargs: Any) -> str | None:
        raise RedisConnectionError("connection refused")

    def setex(self, *args: Any, **kwargs: Any) -> bool:
        raise RedisConnectionError("connection refused")

    def scan_iter(self, *args: Any, **kwargs: Any) -> Iterator[str]:
        raise RedisConnectionError("connection refused")

    def delete(self, *args: Any, **kwargs: Any) -> int:
        raise RedisConnectionError("connection refused")


# --------------------------------------------------------------------------- #
# Unit tests: RedisRevocationStore (fakeredis) and InProcessRevocationStore
# --------------------------------------------------------------------------- #


def _redis_store() -> tuple[RedisRevocationStore, fakeredis.FakeStrictRedis, FakeClock]:
    clock = FakeClock()
    client = fakeredis.FakeStrictRedis(decode_responses=True)
    return RedisRevocationStore(client, clock=clock), client, clock


def test_revoked_jti_is_rejected_until_expiry() -> None:
    store, client, clock = _redis_store()
    store.revoke(jti="jti-1", expires_at=clock.now + 100)
    assert store.is_revoked(jti="jti-1", user_id="u1", issued_at=clock.now)
    assert not store.is_revoked(jti="jti-2", user_id="u1", issued_at=clock.now)
    # The denylist entry outlives the check and expires with the token itself;
    # fakeredis enforces TTLs on real time, so assert the TTL is set and bounded.
    assert 0 < client.ttl("bl:rev:jti:jti-1") <= 100


def test_revoke_ttl_is_the_remaining_token_life() -> None:
    store, client, clock = _redis_store()
    store.revoke(jti="jti-1", expires_at=clock.now + 100)
    ttl = client.ttl("bl:rev:jti:jti-1")
    assert 0 < ttl <= 100


def test_revoke_ignores_already_expired_token() -> None:
    store, client, clock = _redis_store()
    store.revoke(jti="jti-old", expires_at=clock.now - 5)
    assert client.exists("bl:rev:jti:jti-old") == 0


def test_revoke_all_rejects_older_iat_only() -> None:
    store, _client, clock = _redis_store()
    store.revoke_all_for_user(
        user_id="u1", before_epoch=clock.now + 1, ttl_seconds=86_400
    )
    assert store.is_revoked(jti=None, user_id="u1", issued_at=clock.now)
    assert store.is_revoked(jti="some-jti", user_id="u1", issued_at=clock.now)
    assert not store.is_revoked(jti="new-jti", user_id="u1", issued_at=clock.now + 5)
    assert not store.is_revoked(jti="x", user_id="u2", issued_at=clock.now)


def test_in_process_store_mirrors_redis_behaviour() -> None:
    store = InProcessRevocationStore()
    store.revoke(jti="jti-1", expires_at=time.time() + 100)
    assert store.is_revoked(jti="jti-1", user_id="u1", issued_at=time.time())
    store.revoke_all_for_user(
        user_id="u1", before_epoch=time.time() + 1, ttl_seconds=60
    )
    assert store.is_revoked(jti="other", user_id="u1", issued_at=time.time())
    store.reset()
    assert not store.is_revoked(jti="jti-1", user_id="u1", issued_at=time.time())


def test_fails_open_when_store_unavailable() -> None:
    clock = FakeClock()
    store = RedisRevocationStore(BrokenClient(), clock=clock)
    # Neither raising nor recording anything: availability over strictness.
    store.revoke(jti="jti-1", expires_at=clock.now + 100)
    assert not store.is_revoked(jti="jti-1", user_id="u1", issued_at=clock.now)
    store.revoke_all_for_user(
        user_id="u1", before_epoch=clock.now, ttl_seconds=60
    )
    assert not store.is_revoked(jti=None, user_id="u1", issued_at=clock.now)


# --------------------------------------------------------------------------- #
# Integration tests (real app + Postgres)
# --------------------------------------------------------------------------- #


def _login_token(client: TestClient, email: str) -> str:
    register(client, email)
    assert login(client, email).status_code == 200
    token = client.cookies.get("bl_session")
    assert token, "expected a session cookie after login"
    return token


def test_logout_revokes_token_server_side(client: TestClient) -> None:
    token = _login_token(client, "revoke@example.com")
    # Prove the token alone authenticates (not just the cookie jar).
    client.cookies.set("bl_session", token)
    assert client.get("/api/v1/auth/me").status_code == 200

    assert client.post("/api/v1/auth/logout").status_code == 204

    # Replaying the exact same token after logout must now fail.
    client.cookies.set("bl_session", token)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_reset_password_revokes_existing_sessions(
    client: TestClient, email_sender
) -> None:
    from tests.test_auth import _sent_reset_token

    token = _login_token(client, "resetrevoke@example.com")
    client.cookies.set("bl_session", token)
    assert client.get("/api/v1/auth/me").status_code == 200

    resp = client.post(
        "/api/v1/auth/forgot-password", json={"email": "resetrevoke@example.com"}
    )
    assert resp.status_code == 200
    raw = _sent_reset_token(email_sender, "resetrevoke@example.com")
    assert client.post(
        "/api/v1/auth/reset-password", json={"token": raw, "password": "N3w!Passw"}
    ).status_code == 200

    # The pre-reset session is dead even though the JWT is still unexpired.
    client.cookies.set("bl_session", token)
    assert client.get("/api/v1/auth/me").status_code == 401
    # And the new credential works.
    assert login(client, "resetrevoke@example.com", password="N3w!Passw").status_code == 200


def test_revocation_fails_open_when_store_unavailable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_revocation_store(RedisRevocationStore(BrokenClient()))
    token = _login_token(client, "failopen@example.com")
    assert client.post("/api/v1/auth/logout").status_code == 204
    # Store outage: logout could not record anything, so the token still works.
    client.cookies.set("bl_session", token)
    assert client.get("/api/v1/auth/me").status_code == 200


def test_legacy_token_without_jti_still_authenticates(client: TestClient) -> None:
    """Tokens minted before the revocation rollout have no ``jti`` claim."""
    register(client, "legacy@example.com")
    from app.core.db import get_session_factory
    from app.repositories.user_repository import UserRepository

    session = get_session_factory()()
    try:
        user = UserRepository(session).get_by_email("legacy@example.com")
        assert user is not None
    finally:
        session.close()

    from app.core.config import get_settings

    settings = get_settings()
    now = time.time()
    legacy = jwt_lib.encode(
        {
            "sub": str(user.id),
            "role": user.role.value,
            "type": "access",
            "iat": int(now),
            "exp": now + 600,
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    client.cookies.set("bl_session", legacy)
    assert client.get("/api/v1/auth/me").status_code == 200
