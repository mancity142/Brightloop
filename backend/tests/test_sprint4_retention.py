"""Sprint 4.1: retention pruning for alert telemetry and login lockouts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.models.alert_event import AlertEvent
from app.models.login_lockout import LoginLockout
from app.services.retention import purge_alert_events, purge_login_lockouts

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def _session():
    return get_session_factory()()


def _alert(
    *,
    fingerprint: str,
    received_at: datetime,
    status: str = "firing",
) -> AlertEvent:
    return AlertEvent(
        receiver="brightloop-webhook",
        status=status,
        alertname="BrightloopLedgerInvariantViolation",
        severity="critical",
        fingerprint=fingerprint,
        starts_at=received_at - timedelta(minutes=1),
        received_at=received_at,
    )


def _lockout(
    *,
    email: str,
    last_failed_at: datetime,
    locked_until: datetime | None = None,
) -> LoginLockout:
    return LoginLockout(
        email=email,
        failed_attempts=5 if locked_until is not None else 2,
        window_started_at=last_failed_at - timedelta(minutes=10),
        locked_until=locked_until,
        last_failed_at=last_failed_at,
    )


def test_purge_alert_events_removes_only_rows_older_than_retention(
    client: TestClient,
) -> None:
    session = _session()
    try:
        session.add_all(
            [
                _alert(
                    fingerprint="old-firing",
                    received_at=NOW - timedelta(days=31),
                ),
                _alert(
                    fingerprint="old-resolved",
                    received_at=NOW - timedelta(days=40),
                    status="resolved",
                ),
                _alert(
                    fingerprint="recent",
                    received_at=NOW - timedelta(days=5),
                ),
            ]
        )
        session.commit()

        assert purge_alert_events(session, now=NOW) == 2
        session.commit()
        remaining = session.scalars(select(AlertEvent)).all()
        assert [row.fingerprint for row in remaining] == ["recent"]
    finally:
        session.close()


def test_alert_event_retention_days_is_configurable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RETENTION_ALERT_EVENTS_DAYS", "7")
    get_settings.cache_clear()
    try:
        session = _session()
        try:
            session.add_all(
                [
                    _alert(
                        fingerprint="outside",
                        received_at=NOW - timedelta(days=8),
                    ),
                    _alert(
                        fingerprint="inside",
                        received_at=NOW - timedelta(days=6),
                    ),
                ]
            )
            session.commit()
            assert purge_alert_events(session, now=NOW) == 1
            session.commit()
            remaining = session.scalars(select(AlertEvent)).all()
            assert [row.fingerprint for row in remaining] == ["inside"]
        finally:
            session.close()
    finally:
        monkeypatch.delenv("RETENTION_ALERT_EVENTS_DAYS", raising=False)
        get_settings.cache_clear()


def test_purge_login_lockouts_preserves_active_and_recent_lockouts(
    client: TestClient,
) -> None:
    session = _session()
    try:
        session.add_all(
            [
                # Never locked and stale: prune.
                _lockout(
                    email="old-unlocked@example.com",
                    last_failed_at=NOW - timedelta(days=40),
                ),
                # Long-expired lock: prune.
                _lockout(
                    email="old-expired@example.com",
                    last_failed_at=NOW - timedelta(days=60),
                    locked_until=NOW - timedelta(days=31),
                ),
                # Recently expired lock: retain inside the 30-day window.
                _lockout(
                    email="recent-expired@example.com",
                    last_failed_at=NOW - timedelta(days=31),
                    locked_until=NOW - timedelta(days=5),
                ),
                # Active lock must never be pruned even if it started long ago.
                _lockout(
                    email="active-lock@example.com",
                    last_failed_at=NOW - timedelta(days=90),
                    locked_until=NOW + timedelta(minutes=10),
                ),
                # Recent unlocked failures: retain for lockout accounting.
                _lockout(
                    email="recent-unlocked@example.com",
                    last_failed_at=NOW - timedelta(days=5),
                ),
            ]
        )
        session.commit()

        assert purge_login_lockouts(session, now=NOW) == 2
        session.commit()
        emails = set(session.scalars(select(LoginLockout.email)).all())
        assert emails == {
            "recent-expired@example.com",
            "active-lock@example.com",
            "recent-unlocked@example.com",
        }
    finally:
        session.close()
