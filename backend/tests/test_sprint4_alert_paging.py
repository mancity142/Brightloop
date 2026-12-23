"""Sprint 4.1: optional durable outbound paging for Alertmanager alerts."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.metrics import render_domain_counters, reset_metrics
from app.models.alert_event import AlertEvent
from app.models.alert_paging import AlertPagingDelivery, AlertPagingStatus
from app.services.alert_paging import (
    MAX_ATTEMPTS,
    deliver_due_alert_pages,
    purge_alert_paging_history,
)
from app.services.retention import purge_alert_events
from app.services.webhooks import verify_signature
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    STAFF,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

TOKEN = "alert-paging-test-token-0123456789"
SECRET = "alert-paging-test-secret-0123456789"
PAGING_URL = "https://ops.example.test/hooks/alerts"
WEBHOOK = "/api/v1/alerts/webhook"
ALERT_LOG = "/api/v1/admin/alerts"
NO_ORIGIN = {"Origin": "", "Referer": ""}
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


@pytest.fixture()
def paging_env(monkeypatch: pytest.MonkeyPatch):
    def _set(
        *,
        url: str = PAGING_URL,
        secret: str = SECRET,
        token: str = TOKEN,
    ) -> None:
        monkeypatch.setenv("ALERT_PAGING_WEBHOOK_URL", url)
        monkeypatch.setenv("ALERT_PAGING_WEBHOOK_SECRET", secret)
        monkeypatch.setenv("ALERT_WEBHOOK_TOKEN", token)
        get_settings.cache_clear()

    _set()
    yield _set
    # Clear before monkeypatch's automatic undo restores the ambient env so
    # no cached Settings object leaks this fixture into later tests.
    for name in (
        "ALERT_PAGING_WEBHOOK_URL",
        "ALERT_PAGING_WEBHOOK_SECRET",
        "ALERT_WEBHOOK_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()


def _payload(
    *,
    status: str = "firing",
    alertname: str = "BrightloopBackupStale",
    fingerprint: str = "fp-paging-1",
    starts_at: str = "2026-12-22T02:00:00Z",
    ends_at: str = "0001-01-01T00:00:00Z",
) -> dict[str, Any]:
    return {
        "version": "4",
        "receiver": "brightloop-webhook",
        "status": status,
        "groupKey": f'{{}}:{{alertname="{alertname}"}}',
        "alerts": [
            {
                "status": status,
                "labels": {
                    "alertname": alertname,
                    "severity": "critical",
                    "instance": "backend:8000",
                },
                "annotations": {
                    "summary": "Backup manifest is stale.",
                    "description": "Check the backup job.",
                },
                "startsAt": starts_at,
                "endsAt": ends_at,
                "generatorURL": "http://prometheus:9090/graph",
                "fingerprint": fingerprint,
            }
        ],
    }


def _post(
    client: TestClient,
    body: dict[str, Any],
    *,
    token: str = TOKEN,
) -> httpx.Response:
    return client.post(
        WEBHOOK,
        json=body,
        headers={**NO_ORIGIN, "Authorization": f"Bearer {token}"},
    )


def _deliveries() -> list[AlertPagingDelivery]:
    session = get_session_factory()()
    try:
        return list(
            session.scalars(
                select(AlertPagingDelivery).order_by(
                    AlertPagingDelivery.created_at, AlertPagingDelivery.id
                )
            )
        )
    finally:
        session.close()


def test_ingest_enqueues_only_new_alerts_and_reports_paging_enabled(
    client: TestClient, paging_env
) -> None:
    first = _post(client, _payload())
    assert first.status_code == 202, first.text
    assert first.json() == {"received": 1, "ingested": 1, "duplicates": 0}

    repeat = _post(client, _payload())
    assert repeat.status_code == 202
    assert repeat.json() == {"received": 1, "ingested": 0, "duplicates": 1}

    resolved = _post(
        client,
        _payload(status="resolved", ends_at="2026-12-22T02:30:00Z"),
    )
    assert resolved.status_code == 202
    assert resolved.json()["ingested"] == 1

    session = get_session_factory()()
    try:
        events = list(session.scalars(select(AlertEvent)))
        deliveries = list(
            session.scalars(
                select(AlertPagingDelivery).order_by(AlertPagingDelivery.created_at)
            )
        )
        assert len(events) == 2
        assert len(deliveries) == 2
        assert {row.target_url for row in deliveries} == {PAGING_URL}
        assert {row.status for row in deliveries} == {
            AlertPagingStatus.pending
        }
        assert all(row.attempts == 0 for row in deliveries)
        assert {row.alert_event_id for row in deliveries} == {
            event.id for event in events
        }
    finally:
        session.close()

    _login(client, STAFF)
    listed = client.get(ALERT_LOG)
    assert listed.status_code == 200
    assert listed.json()["paging_enabled"] is True


def test_ingest_is_log_only_when_paging_url_is_unset(
    client: TestClient, paging_env
) -> None:
    paging_env(url="")
    response = _post(client, _payload(fingerprint="fp-log-only"))
    assert response.status_code == 202
    assert response.json()["ingested"] == 1

    session = get_session_factory()()
    try:
        assert len(list(session.scalars(select(AlertEvent)))) == 1
        assert list(session.scalars(select(AlertPagingDelivery))) == []
    finally:
        session.close()

    _login(client, STAFF)
    body = client.get(ALERT_LOG).json()
    assert body["total"] == 1
    assert body["paging_enabled"] is False


def test_delivery_signs_the_alert_payload_and_is_idempotent(
    client: TestClient, paging_env
) -> None:
    reset_metrics()
    response = _post(client, _payload(fingerprint="fp-delivered"))
    assert response.status_code == 202
    assert response.json()["ingested"] == 1
    delivery = _deliveries()[0]

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(204)

    now = datetime.now(UTC) + timedelta(seconds=1)
    session = get_session_factory()()
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as http:
            stats = deliver_due_alert_pages(session, client=http, now=now)
            again = deliver_due_alert_pages(session, client=http, now=now)
    finally:
        session.close()

    assert stats == {"claimed": 1, "succeeded": 1, "retried": 0, "dead": 0}
    assert again == {"claimed": 0, "succeeded": 0, "retried": 0, "dead": 0}
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == PAGING_URL
    assert request.headers["X-Brightloop-Delivery"] == str(delivery.id)
    assert request.headers["X-Brightloop-Alert"] == str(
        delivery.alert_event_id
    )
    body = request.content
    assert verify_signature(
        secret=SECRET,
        body=body,
        header=request.headers["X-Brightloop-Signature"],
        now=now,
    )
    payload = json.loads(body)
    assert payload["id"] == str(delivery.alert_event_id)
    assert payload["status"] == "firing"
    assert payload["alertname"] == "BrightloopBackupStale"
    assert payload["severity"] == "critical"
    assert payload["fingerprint"] == "fp-delivered"
    assert payload["ends_at"] is None
    assert payload["labels"]["instance"] == "backend:8000"
    assert payload["annotations"]["description"] == "Check the backup job."

    session = get_session_factory()()
    try:
        stored = session.get(AlertPagingDelivery, delivery.id)
        assert stored is not None
        assert stored.status == AlertPagingStatus.succeeded
        assert stored.attempts == 1
        assert stored.response_status == 204
        assert stored.delivered_at == now
        assert stored.last_error is None
    finally:
        session.close()
    counters = render_domain_counters()
    assert 'bl_alert_paging_deliveries_total{result="claimed"} 1' in counters
    assert 'bl_alert_paging_deliveries_total{result="succeeded"} 1' in counters


def test_signature_header_is_omitted_when_secret_is_unset(
    client: TestClient, paging_env
) -> None:
    paging_env(secret="")
    assert _post(client, _payload(fingerprint="fp-unsigned")).status_code == 202
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    session = get_session_factory()()
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as http:
            stats = deliver_due_alert_pages(
                session, client=http, now=datetime.now(UTC) + timedelta(seconds=1)
            )
    finally:
        session.close()
    assert stats["succeeded"] == 1
    assert "X-Brightloop-Signature" not in seen[0].headers


def test_failed_delivery_retries_with_backoff_then_marks_dead(
    client: TestClient, paging_env
) -> None:
    assert _post(client, _payload(fingerprint="fp-retry")).status_code == 202
    delivery = _deliveries()[0]
    statuses = iter([503, 503])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses))

    base = datetime.now(UTC) + timedelta(seconds=1)
    session = get_session_factory()()
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as http:
            first = deliver_due_alert_pages(session, client=http, now=base)
            # Not due yet: the 60-second retry backoff is respected.
            early = deliver_due_alert_pages(
                session, client=http, now=base + timedelta(seconds=30)
            )
    finally:
        session.close()

    assert first == {"claimed": 1, "succeeded": 0, "retried": 1, "dead": 0}
    assert early == {"claimed": 0, "succeeded": 0, "retried": 0, "dead": 0}
    session = get_session_factory()()
    try:
        row = session.get(AlertPagingDelivery, delivery.id)
        assert row is not None
        assert row.status == AlertPagingStatus.pending
        assert row.attempts == 1
        assert row.response_status == 503
        assert row.last_error == "HTTP 503"
        assert row.available_at == base + timedelta(seconds=60)
        # Advance to the final allowed attempt.
        row.attempts = MAX_ATTEMPTS - 1
        row.available_at = base - timedelta(seconds=1)
        session.commit()
    finally:
        session.close()

    session = get_session_factory()()
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as http:
            final = deliver_due_alert_pages(
                session, client=http, now=base + timedelta(seconds=61)
            )
    finally:
        session.close()

    assert final == {"claimed": 1, "succeeded": 0, "retried": 0, "dead": 1}
    session = get_session_factory()()
    try:
        row = session.get(AlertPagingDelivery, delivery.id)
        assert row is not None
        assert row.status == AlertPagingStatus.dead
        assert row.attempts == MAX_ATTEMPTS
        assert row.response_status == 503
        assert row.last_error == "HTTP 503"
    finally:
        session.close()


def test_retention_keeps_undelivered_alerts_and_prunes_terminal_paging_rows(
    client: TestClient,
) -> None:
    session = get_session_factory()()
    try:
        old_pending_event = AlertEvent(
            receiver="brightloop-webhook",
            status="firing",
            alertname="BrightloopBackupStale",
            severity="critical",
            fingerprint="fp-old-pending",
            starts_at=NOW - timedelta(days=45),
            received_at=NOW - timedelta(days=45),
            labels={},
            annotations={},
        )
        old_terminal_event = AlertEvent(
            receiver="brightloop-webhook",
            status="resolved",
            alertname="BrightloopBackupStale",
            severity="critical",
            fingerprint="fp-old-terminal",
            starts_at=NOW - timedelta(days=45),
            received_at=NOW - timedelta(days=45),
            labels={},
            annotations={},
        )
        recent_terminal_event = AlertEvent(
            receiver="brightloop-webhook",
            status="firing",
            alertname="BrightloopBackupStale",
            severity="critical",
            fingerprint="fp-recent-terminal",
            starts_at=NOW - timedelta(days=5),
            received_at=NOW - timedelta(days=5),
            labels={},
            annotations={},
        )
        session.add_all(
            [old_pending_event, old_terminal_event, recent_terminal_event]
        )
        session.flush()
        session.add_all(
            [
                AlertPagingDelivery(
                    alert_event_id=old_pending_event.id,
                    target_url=PAGING_URL,
                    status=AlertPagingStatus.pending,
                    available_at=NOW - timedelta(days=45),
                    created_at=NOW - timedelta(days=45),
                ),
                AlertPagingDelivery(
                    alert_event_id=old_terminal_event.id,
                    target_url=PAGING_URL,
                    status=AlertPagingStatus.succeeded,
                    attempts=1,
                    delivered_at=NOW - timedelta(days=45),
                    created_at=NOW - timedelta(days=45),
                    available_at=NOW - timedelta(days=45),
                ),
                AlertPagingDelivery(
                    alert_event_id=recent_terminal_event.id,
                    target_url=PAGING_URL,
                    status=AlertPagingStatus.dead,
                    attempts=MAX_ATTEMPTS,
                    created_at=NOW - timedelta(days=5),
                    available_at=NOW - timedelta(days=5),
                ),
            ]
        )
        session.commit()

        # Terminal paging rows older than 30 days are pruned; pending ones stay.
        assert purge_alert_paging_history(session, now=NOW) == 1
        session.commit()

        # Old alert events are pruned except the one with an undelivered page.
        assert purge_alert_events(session, now=NOW) == 1
        session.commit()
        remaining_events = set(session.scalars(select(AlertEvent.fingerprint)))
        assert remaining_events == {
            "fp-old-pending",
            "fp-recent-terminal",
        }
        remaining_deliveries = list(
            session.scalars(select(AlertPagingDelivery))
        )
        assert {row.alert_event_id for row in remaining_deliveries} == {
            old_pending_event.id,
            recent_terminal_event.id,
        }
    finally:
        session.close()
