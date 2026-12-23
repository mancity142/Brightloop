"""Sprint 4: Alertmanager webhook receiver and admin alert log."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.metrics import render_domain_counters, reset_metrics
from app.models.alert_event import AlertEvent
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    STAFF,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

TOKEN = "alert-webhook-test-token-0123456789"
WEBHOOK = "/api/v1/alerts/webhook"
ALERT_LOG = "/api/v1/admin/alerts"
# Alertmanager-facing clients are not browsers: no Origin/Referer headers and
# no session cookie. The bearer token is the only credential.
NO_ORIGIN = {"Origin": "", "Referer": ""}


@pytest.fixture()
def webhook_token(monkeypatch: pytest.MonkeyPatch):
    def _set(token: str) -> None:
        monkeypatch.setenv("ALERT_WEBHOOK_TOKEN", token)
        get_settings.cache_clear()

    _set(TOKEN)
    yield _set
    get_settings.cache_clear()


def _headers(token: str = TOKEN) -> dict[str, str]:
    return {**NO_ORIGIN, "Authorization": f"Bearer {token}"}


def _alert(
    *,
    status: str = "firing",
    alertname: str = "BrightloopLedgerInvariantViolation",
    severity: str = "critical",
    fingerprint: str | None = "abc123def4567890",
    starts_at: str = "2026-12-22T02:00:00Z",
    ends_at: str | None = "0001-01-01T00:00:00Z",
    labels: dict[str, str] | None = None,
    annotations: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "labels": labels
        if labels is not None
        else {"alertname": alertname, "severity": severity, "instance": "backend:8000"},
        "annotations": annotations
        if annotations is not None
        else {"summary": "Ledger invariant violated", "description": "check the ledger"},
        "startsAt": starts_at,
        "endsAt": ends_at,
        "generatorURL": "http://prometheus:9090/graph?g0.expr=bl_ledger",
        "fingerprint": fingerprint,
    }


def _payload(
    *alerts: dict[str, Any],
    status: str = "firing",
    receiver: str = "brightloop-webhook",
    group_key: str = '{}:{alertname="BrightloopLedgerInvariantViolation"}',
) -> dict[str, Any]:
    return {
        "version": "4",
        "groupKey": group_key,
        "truncatedAlerts": 0,
        "status": status,
        "receiver": receiver,
        "groupLabels": {"alertname": "BrightloopLedgerInvariantViolation"},
        "commonLabels": {"severity": "critical"},
        "commonAnnotations": {"summary": "Ledger invariant violated"},
        "externalURL": "http://alertmanager:9093",
        "alerts": list(alerts),
    }


def _rows() -> list[AlertEvent]:
    session = get_session_factory()()
    try:
        return list(
            session.scalars(select(AlertEvent).order_by(AlertEvent.received_at))
        )
    finally:
        session.close()


def test_receiver_rejects_missing_or_wrong_token_without_storing(
    client: TestClient, webhook_token
) -> None:
    reset_metrics()
    body = _payload(_alert())

    missing = client.post(WEBHOOK, json=body, headers=NO_ORIGIN)
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "authentication_error"

    wrong = client.post(WEBHOOK, json=body, headers=_headers("not-the-token"))
    assert wrong.status_code == 401

    # Scheme is part of the credential: a bare token is not accepted.
    bare = client.post(
        WEBHOOK, json=body, headers={**NO_ORIGIN, "Authorization": TOKEN}
    )
    assert bare.status_code == 401

    assert _rows() == []
    counters = render_domain_counters()
    assert 'bl_alert_webhooks_total{result="rejected"} 3' in counters


def test_receiver_is_disabled_when_no_token_is_configured(
    client: TestClient, webhook_token
) -> None:
    webhook_token("")
    response = client.post(WEBHOOK, json=_payload(_alert()), headers=NO_ORIGIN)
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "service_unavailable"
    assert error["details"]["reason"] == "alert_webhook_disabled"
    assert _rows() == []


def test_firing_notification_is_stored_and_repeats_are_deduplicated(
    client: TestClient, webhook_token
) -> None:
    reset_metrics()
    firing = _payload(_alert())

    # No session cookie and no Origin/Referer: the bearer token is enough.
    first = client.post(WEBHOOK, json=firing, headers=_headers())
    assert first.status_code == 202, first.text
    assert first.json() == {"received": 1, "ingested": 1, "duplicates": 0}

    # Alertmanager re-sends the same active alert on its repeat interval;
    # the unique constraint drops it instead of growing the log.
    repeat = client.post(WEBHOOK, json=firing, headers=_headers())
    assert repeat.status_code == 202
    assert repeat.json() == {"received": 1, "ingested": 0, "duplicates": 1}

    rows = _rows()
    assert len(rows) == 1
    row = rows[0]
    assert row.receiver == "brightloop-webhook"
    assert row.status == "firing"
    assert row.alertname == "BrightloopLedgerInvariantViolation"
    assert row.severity == "critical"
    assert row.fingerprint == "abc123def4567890"
    assert row.starts_at.year == 2026
    # Go's zero end time on an active alert is stored as NULL.
    assert row.ends_at is None
    assert row.group_key == '{}:{alertname="BrightloopLedgerInvariantViolation"}'
    assert row.labels["instance"] == "backend:8000"
    assert row.annotations["summary"] == "Ledger invariant violated"
    assert row.generator_url == "http://prometheus:9090/graph?g0.expr=bl_ledger"
    assert row.received_at is not None

    # A RESOLVED notification for the same alert is a new, distinct row.
    resolved = _payload(
        _alert(
            status="resolved",
            starts_at="2026-12-22T02:00:00Z",
            ends_at="2026-12-22T03:30:00Z",
        ),
        status="resolved",
    )
    done = client.post(WEBHOOK, json=resolved, headers=_headers())
    assert done.status_code == 202
    assert done.json() == {"received": 1, "ingested": 1, "duplicates": 0}
    done_repeat = client.post(WEBHOOK, json=resolved, headers=_headers())
    assert done_repeat.json() == {"received": 1, "ingested": 0, "duplicates": 1}

    rows = _rows()
    assert [(row.status, row.fingerprint) for row in rows] == [
        ("firing", "abc123def4567890"),
        ("resolved", "abc123def4567890"),
    ]
    assert rows[1].ends_at is not None
    assert rows[1].ends_at.hour == 3
    assert rows[1].ends_at.tzinfo is not None

    counters = render_domain_counters()
    assert 'bl_alert_webhooks_total{result="ingested"} 2' in counters
    assert 'bl_alert_webhooks_total{result="duplicate"} 2' in counters


def test_batch_partial_ingest_and_missing_fingerprint_is_derived(
    client: TestClient, webhook_token
) -> None:
    reset_metrics()
    labels_a = {"alertname": "BrightloopBackupStale", "severity": "critical"}
    labels_b = {"alertname": "BrightloopBackupStale", "severity": "warning"}

    # No fingerprint fields: a deterministic digest of the sorted labels is
    # used, so a repeat of the same label set still deduplicates.
    first = client.post(
        WEBHOOK,
        json=_payload(
            _alert(
                alertname="BrightloopBackupStale",
                labels=labels_a,
                fingerprint=None,
                starts_at="2026-12-22T04:00:00Z",
            )
        ),
        headers=_headers(),
    )
    assert first.status_code == 202
    assert first.json()["ingested"] == 1

    # One repeat + one new label set in the same delivery: partial.
    mixed = client.post(
        WEBHOOK,
        json=_payload(
            _alert(
                alertname="BrightloopBackupStale",
                labels=labels_a,
                fingerprint=None,
                starts_at="2026-12-22T04:00:00Z",
            ),
            _alert(
                alertname="BrightloopBackupStale",
                labels=labels_b,
                fingerprint="",
                starts_at="2026-12-22T04:05:00Z",
            ),
        ),
        headers=_headers(),
    )
    assert mixed.status_code == 202
    assert mixed.json() == {"received": 2, "ingested": 1, "duplicates": 1}

    rows = _rows()
    assert len(rows) == 2
    assert {row.severity for row in rows} == {"critical", "warning"}
    # Derived fingerprints are 16 hex chars and differ by label set.
    assert all(len(row.fingerprint) == 16 for row in rows)
    assert len({row.fingerprint for row in rows}) == 2

    counters = render_domain_counters()
    assert 'bl_alert_webhooks_total{result="ingested"} 1' in counters
    assert 'bl_alert_webhooks_total{result="partial"} 1' in counters


def test_malformed_payloads_are_rejected_and_store_nothing(
    client: TestClient, webhook_token
) -> None:
    # No alerts at all.
    empty = client.post(WEBHOOK, json=_payload(), headers=_headers())
    assert empty.status_code == 422

    # Missing start time: the dedup key would be undefined.
    missing_start = _alert()
    del missing_start["startsAt"]
    bad = client.post(WEBHOOK, json=_payload(missing_start), headers=_headers())
    assert bad.status_code == 422

    # Status is only firing or resolved.
    bad_status = _payload({**_alert(), "status": "pending"})
    assert client.post(WEBHOOK, json=bad_status, headers=_headers()).status_code == 422

    # Not JSON at all.
    raw = client.post(
        WEBHOOK,
        content=b"not-json",
        headers={**_headers(), "Content-Type": "application/json"},
    )
    assert raw.status_code == 422
    assert _rows() == []


def test_admin_alert_log_filters_paginates_and_requires_staff(
    client: TestClient, webhook_token
) -> None:
    deliveries = [
        _payload(
            _alert(
                alertname="BrightloopLedgerInvariantViolation",
                fingerprint="fp-ledger-1",
                starts_at="2026-12-22T01:00:00Z",
            )
        ),
        _payload(
            _alert(
                alertname="BrightloopBackupStale",
                severity="critical",
                fingerprint="fp-backup-1",
                starts_at="2026-12-22T02:00:00Z",
            )
        ),
        _payload(
            _alert(
                status="resolved",
                alertname="BrightloopBackupStale",
                severity="critical",
                fingerprint="fp-backup-1",
                starts_at="2026-12-22T02:00:00Z",
                ends_at="2026-12-22T02:30:00Z",
            ),
            status="resolved",
        ),
    ]
    for delivery in deliveries:
        response = client.post(WEBHOOK, json=delivery, headers=_headers())
        assert response.status_code == 202
        assert response.json()["ingested"] == 1

    # Anonymous and non-staff callers cannot read operational alert history.
    assert client.get(ALERT_LOG).status_code == 401
    _login(client, CUSTOMER)
    assert client.get(ALERT_LOG).status_code == 403

    _login(client, STAFF)
    everything = client.get(ALERT_LOG)
    assert everything.status_code == 200, everything.text
    body = everything.json()
    assert body["total"] == 3
    assert body["limit"] == 50
    assert body["offset"] == 0
    assert body["paging_enabled"] is False
    # Newest first; the resolved notification was received last.
    assert [item["status"] for item in body["items"]] == [
        "resolved",
        "firing",
        "firing",
    ]

    firing = client.get(ALERT_LOG, params={"status": "firing"}).json()
    assert firing["total"] == 2
    assert {item["status"] for item in firing["items"]} == {"firing"}

    backup = client.get(
        ALERT_LOG, params={"alertname": "BrightloopBackupStale"}
    ).json()
    assert backup["total"] == 2
    assert {item["alertname"] for item in backup["items"]} == {
        "BrightloopBackupStale"
    }

    page = client.get(ALERT_LOG, params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 3
    assert page["limit"] == 1
    assert page["offset"] == 1
    assert len(page["items"]) == 1
    # Newest first: resolved backup, firing backup, firing ledger.
    assert page["items"][0]["fingerprint"] == "fp-backup-1"
    assert page["items"][0]["status"] == "firing"
    item = page["items"][0]
    assert set(item) == {
        "id",
        "receiver",
        "status",
        "alertname",
        "severity",
        "fingerprint",
        "starts_at",
        "ends_at",
        "group_key",
        "labels",
        "annotations",
        "generator_url",
        "received_at",
    }
    assert item["ends_at"] is None
    assert client.get(ALERT_LOG, params={"limit": 0}).status_code == 422
    assert client.get(ALERT_LOG, params={"status": "pending"}).status_code == 422
    # Admins can read it too.
    _login(client, ADMIN)
    assert client.get(ALERT_LOG).status_code == 200
