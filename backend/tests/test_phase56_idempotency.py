"""Phase 56: Postgres-backed API idempotency.

The key must commit with the business transaction, replays must return the
stored response, and a reused key with different bytes must be rejected.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.clock import FrozenClock
from app.core.db import get_session_factory
from app.models.idempotency import IdempotencyKey
from app.models.user import User
from tests.test_payments import (  # noqa: F401  (fixture registration)
    ADMIN,
    _login,
    _seed_users,
)

pytestmark = pytest.mark.usefixtures("_seed_users")


def _count_keys() -> int:
    session = get_session_factory()()
    try:
        return int(session.scalar(select(func.count()).select_from(IdempotencyKey)) or 0)
    finally:
        session.close()


def test_same_key_replays_stored_response_without_side_effect(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    headers = {"Idempotency-Key": "product-once-1"}
    body = {"name": "Idempotent Suite"}
    first = client.post("/api/v1/products", json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert "Idempotency-Replayed" not in first.headers

    second = client.post("/api/v1/products", json=body, headers=headers)
    assert second.status_code == 201
    assert second.headers["Idempotency-Replayed"] == "true"
    assert second.json() == first.json()

    # Only one product exists despite two successful responses.
    products = client.get("/api/v1/products").json()
    assert [p["name"] for p in products].count("Idempotent Suite") == 1
    assert _count_keys() == 1


def test_same_key_different_body_is_422(client: TestClient) -> None:
    _login(client, ADMIN)
    headers = {"Idempotency-Key": "body-check-1"}
    assert client.post(
        "/api/v1/products", json={"name": "Original"}, headers=headers
    ).status_code == 201
    resp = client.post(
        "/api/v1/products", json={"name": "Different"}, headers=headers
    )
    assert resp.status_code == 422
    error = resp.json()["error"]
    assert error["code"] == "idempotency_key_reused"


def test_failed_request_rolls_back_the_key(client: TestClient) -> None:
    """A 4xx must not burn the key: the client can retry the same operation."""
    _login(client, ADMIN)
    headers = {"Idempotency-Key": "retry-after-error"}
    bad = client.post("/api/v1/products", json={}, headers=headers)
    assert bad.status_code == 422
    assert _count_keys() == 0

    good = client.post(
        "/api/v1/products", json={"name": "After Error"}, headers=headers
    )
    assert good.status_code == 201
    assert _count_keys() == 1


def test_key_length_and_auth_scope(client: TestClient) -> None:
    _login(client, ADMIN)
    too_long = client.post(
        "/api/v1/products",
        json={"name": "Nope"},
        headers={"Idempotency-Key": "x" * 256},
    )
    assert too_long.status_code == 422
    assert too_long.json()["error"]["code"] == "invalid_idempotency_key"

    # Logging out must make a replay impossible: the cached body is never
    # served without a valid, non-revoked session.
    key = {"Idempotency-Key": "logout-replay"}
    assert client.post(
        "/api/v1/products", json={"name": "Before Logout"}, headers=key
    ).status_code == 201
    client.post("/api/v1/auth/logout")
    replay = client.post(
        "/api/v1/products", json={"name": "Before Logout"}, headers=key
    )
    assert replay.status_code == 401


def test_get_ignores_idempotency_key(client: TestClient) -> None:
    _login(client, ADMIN)
    resp = client.get(
        "/api/v1/products", headers={"Idempotency-Key": "unused-on-get"}
    )
    assert resp.status_code == 200
    assert _count_keys() == 0


def test_completed_at_uses_the_injected_clock(client: TestClient) -> None:
    from app.core.clock import SystemClock

    instant = FrozenClock(datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC))
    _login(client, ADMIN)
    client.app.state.clock = instant
    try:
        resp = client.post(
            "/api/v1/products",
            json={"name": "Clock Product"},
            headers={"Idempotency-Key": "clock-key"},
        )
    finally:
        client.app.state.clock = SystemClock()
    assert resp.status_code == 201

    session = get_session_factory()()
    try:
        row = session.scalar(select(IdempotencyKey))
        assert row is not None
        assert row.completed_at == instant.instant
    finally:
        session.close()


def test_in_flight_key_returns_409(client: TestClient) -> None:
    """A key claimed by a still-running request must not be replayed."""
    _login(client, ADMIN)
    session = get_session_factory()()
    try:
        admin_id = session.scalar(select(User.id).where(User.email == ADMIN))
        assert admin_id is not None
        path = "/api/v1/admin/billing/run"
        digest = hashlib.sha256(("POST\n" + path + "?\n").encode()).hexdigest()
        session.add(
            IdempotencyKey(
                scope=str(admin_id),
                key="in-flight-1",
                method="POST",
                path=path,
                request_hash=digest,
                status="in_progress",
            )
        )
        session.commit()
    finally:
        session.close()

    resp = client.post(path, headers={"Idempotency-Key": "in-flight-1"})
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "idempotency_key_in_progress"


def test_retention_purges_only_old_completed_keys() -> None:
    from datetime import timedelta

    from app.services.idempotency import purge_idempotency_keys

    now = datetime(2030, 1, 10, 12, 0, tzinfo=UTC)
    session = get_session_factory()()
    try:
        session.add_all(
            [
                IdempotencyKey(
                    scope="u1", key="old-done", method="POST", path="/x",
                    request_hash="a" * 64, status="completed",
                    created_at=now - timedelta(days=8),
                ),
                IdempotencyKey(
                    scope="u1", key="old-stuck", method="POST", path="/x",
                    request_hash="b" * 64, status="in_progress",
                    created_at=now - timedelta(days=8),
                ),
                IdempotencyKey(
                    scope="u1", key="recent-done", method="POST", path="/x",
                    request_hash="c" * 64, status="completed",
                    created_at=now - timedelta(days=1),
                ),
            ]
        )
        session.commit()

        assert purge_idempotency_keys(session, now=now) == 1
        session.commit()
        remaining = sorted(session.scalars(select(IdempotencyKey.key)))
        assert remaining == ["old-stuck", "recent-done"]
    finally:
        session.close()
