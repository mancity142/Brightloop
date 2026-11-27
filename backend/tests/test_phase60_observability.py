"""Phase 60: cached DB-derived metrics and verified-backup freshness gauges."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import health
from app.core.db import get_session_factory
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    _create_subscription,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")


def test_db_gauge_cache_reuses_the_exposition_within_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    health.reset_db_gauge_cache()
    calls: list[int] = []

    def fake_render(session: object) -> str:
        calls.append(1)
        return "bl_db_probe 1"

    monkeypatch.setattr(health, "_render_db_gauges", fake_render)
    session = get_session_factory()()
    try:
        assert health._render_db_gauges_cached(session) == "bl_db_probe 1"
        assert health._render_db_gauges_cached(session) == "bl_db_probe 1"
        assert len(calls) == 1
        health.reset_db_gauge_cache()
        assert health._render_db_gauges_cached(session) == "bl_db_probe 1"
        assert len(calls) == 2
    finally:
        session.close()
        health.reset_db_gauge_cache()


def test_backup_status_files_are_parsed(tmp_path: Path) -> None:
    (tmp_path / "local.prom").write_text(
        "# HELP billing_backup_last_verified_timestamp_seconds ignored\n"
        "# TYPE billing_backup_last_verified_timestamp_seconds gauge\n"
        "billing_backup_last_verified_timestamp_seconds 1700000000\n",
        encoding="utf-8",
    )
    (tmp_path / "s3.prom").write_text(
        "billing_backup_last_s3_verified_timestamp_seconds 1700000100\n",
        encoding="utf-8",
    )

    body = health._render_backup_gauges(tmp_path)

    assert "billing_backup_last_verified_timestamp_seconds 1700000000" in body
    assert "billing_backup_last_s3_verified_timestamp_seconds 1700000100" in body
    assert "# TYPE billing_backup_last_verified_timestamp_seconds gauge" in body
    assert "ignored" not in body


def test_backup_status_ignores_unknown_and_malformed_lines(tmp_path: Path) -> None:
    (tmp_path / "status.prom").write_text(
        "billing_not_a_metric 1\n"
        "billing_backup_last_verified_timestamp_seconds not-a-number\n"
        "billing_backup_last_offsite_verified_timestamp_seconds 1700000200\n",
        encoding="utf-8",
    )

    body = health._render_backup_gauges(tmp_path)

    assert "billing_not_a_metric" not in body
    assert "not-a-number" not in body
    assert "billing_backup_last_offsite_verified_timestamp_seconds 1700000200" in body


def test_backup_status_missing_directory_produces_no_series(tmp_path: Path) -> None:
    assert health._render_backup_gauges(tmp_path / "missing") == ""


def test_metrics_exposes_billing_aliases_and_backup_freshness(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _create_subscription(client)
    _login(client, ADMIN)
    monkeypatch.setattr(health.get_settings(), "backup_status_dir", str(tmp_path))
    (tmp_path / "local.prom").write_text(
        "billing_backup_last_verified_timestamp_seconds 1700000000\n",
        encoding="utf-8",
    )
    health.reset_db_gauge_cache()

    response = client.get("/api/v1/metrics")

    assert response.status_code == 200
    body = response.text
    for name in (
        "billing_outbox_oldest_pending_age_seconds",
        "billing_webhook_dead_letter_total",
        "billing_ledger_invariant_violations_total",
        "billing_backup_last_verified_timestamp_seconds",
    ):
        assert name in body, name
    assert "billing_ledger_invariant_violations_total 0" in body
    assert "billing_backup_last_verified_timestamp_seconds 1700000000" in body
