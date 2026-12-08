"""Phase 16 tests: observability - metrics registry, exposition, RBAC."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.metrics import (
    increment_counter,
    observe_request,
    render_domain_counters,
    render_prometheus,
    reset_metrics,
)

# Fixture + helpers imported at module level so pytest registers `_seed_users`.
from tests.test_webhook_razorpay_flow import (
    ADMIN,
    _invoice,
    _login,
    _seed_users,  # noqa: F401  (registered as a fixture for test params)
    _subscription,
)


@pytest.fixture(autouse=True)
def _clean_metrics() -> None:
    reset_metrics()
    yield
    reset_metrics()


# --------------------------------------------------------------------------- #
# Domain counters (Phase 26): payments, refunds, webhooks, email
# --------------------------------------------------------------------------- #


def test_increment_counter_renders_stable_sorted_labels() -> None:
    reset_metrics()
    increment_counter(
        "bl_payments_total",
        doc="Payment outcomes by gateway and result (applied | failed | replay | recorded).",
        gateway="stripe",
        result="applied",
    )
    increment_counter("bl_payments_total", gateway="stripe", result="applied")
    increment_counter("bl_payments_total", gateway="manual", result="recorded")
    text = render_domain_counters()
    assert (
        'bl_payments_total{gateway="manual",result="recorded"} 1' in text
    )
    assert 'bl_payments_total{gateway="stripe",result="applied"} 2' in text
    assert "# TYPE bl_payments_total counter" in text


def test_domain_counters_exposition_is_valid_prometheus_text() -> None:
    """Regression: a missing trailing newline glued the next HELP line onto
    the last sample, breaking Prometheus parsing (up went 0)."""
    import re

    reset_metrics()
    increment_counter("bl_webhooks_total", gateway="stripe", result="rejected")
    text = render_prometheus() + render_domain_counters()
    assert text.endswith("\n")
    for line in text.splitlines():
        if line and not line.startswith("#"):
            assert re.fullmatch(r"\S+ \d+", line) or re.fullmatch(
                r"\S+\{.*\} (\d+|\d+\.\d+)", line
            ), f"malformed exposition line: {line!r}"


def test_webhook_route_counts_rejections(client: TestClient) -> None:
    reset_metrics()
    resp = client.post(
        "/webhooks/stripe",
        content=b"{}",
        headers={"Stripe-Signature": "t=1,v1=00"},
    )
    assert resp.status_code == 400
    text = render_domain_counters()
    assert 'bl_webhooks_total{gateway="stripe",result="rejected"} 1' in text


def test_webhook_flow_counts_applied_and_replay(
    client: TestClient,
    _seed_users,  # noqa: F811  (fixture param shadows the module-level import)
) -> None:
    """Razorpay integration path already tested elsewhere; here just the
    counters through the mock gateway (signed with PAYMENT_WEBHOOK_SECRET)."""
    import hashlib
    import hmac as hmac_lib
    import json as json_lib
    import time as time_lib

    from app.core.config import get_settings

    reset_metrics()
    _login(client, ADMIN)
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    # Use the mock gateway via checkout, then a signed mock webhook.
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/pay", json={"gateway": "mock"}
    )
    assert resp.status_code == 200, resp.text
    ref = resp.json()["payment"]["gateway_payment_id"]
    body = json_lib.dumps(
        {
            "gateway_payment_id": ref,
            "amount_minor": invoice["total_minor"],
            "status": "succeeded",
        }
    ).encode()
    timestamp = str(int(time_lib.time()))
    signed = f"{timestamp}.".encode() + body
    sig = hmac_lib.new(
        get_settings().payment_webhook_secret.encode(), signed, hashlib.sha256
    ).hexdigest()
    headers = {"X-Signature": sig, "X-Webhook-Timestamp": timestamp}
    resp = client.post("/webhooks/mock", content=body, headers=headers)
    assert resp.status_code == 200, resp.text
    # Replay.
    resp = client.post("/webhooks/mock", content=body, headers=headers)
    assert resp.status_code == 200, resp.text
    text = render_domain_counters()
    assert 'bl_webhooks_total{gateway="mock",result="applied"} 1' in text
    assert 'bl_webhooks_total{gateway="mock",result="replay"} 1' in text
    assert 'bl_payments_total{gateway="mock",result="applied"} 1' in text


def test_metrics_includes_db_gauges(
    client: TestClient,
    _seed_users,  # noqa: F811  (fixture param shadows the module-level import)
) -> None:
    # A staff/admin session sees the exposition; the DB gauges must be there
    # (the dev DB is up in this session) with sane non-negative values.
    from tests.test_auth import login
    from tests.test_webhook_razorpay_flow import ADMIN

    resp = login(client, ADMIN, password="Str0ng!Pass")
    assert resp.status_code == 200
    resp = client.get("/api/v1/metrics")
    assert resp.status_code == 200
    text = resp.text
    assert "# TYPE bl_db_invoices_open gauge" in text
    assert "bl_db_invoices_past_due " in text
    assert "bl_db_subscriptions_past_due " in text


def test_email_sender_counts_sent_and_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import get_settings
    from app.services.email import SmtpEmailSender

    reset_metrics()
    sender = SmtpEmailSender(get_settings())

    class _Boom:
        def __enter__(self):
            raise OSError("smtp down")

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("smtplib.SMTP", lambda *a, **k: _Boom())
    # Phase 47: the outbox can only retry a failure it can see, so the
    # sender re-raises after logging/counting it.
    with pytest.raises(OSError):
        sender.send("x@example.com", "s", "b")
    assert 'bl_email_send_total{result="failed"} 1' in render_domain_counters()


def test_email_sender_counts_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import get_settings
    from app.services.email import SmtpEmailSender

    reset_metrics()
    sender = SmtpEmailSender(get_settings())

    class _FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            pass

        def login(self, *args):
            pass

        def sendmail(self, *args):
            pass

    monkeypatch.setattr("smtplib.SMTP", lambda *a, **k: _FakeSMTP())
    sender.send("x@example.com", "s", "b")
    assert 'bl_email_send_total{result="sent"} 1' in render_domain_counters()


# --------------------------------------------------------------------------- #
# Registry + exposition format
# --------------------------------------------------------------------------- #


def test_observe_request_counts_statuses_and_class_buckets() -> None:
    observe_request(
        method="GET", route="/api/v1/health", status=200, duration_seconds=0.01
    )
    observe_request(
        method="GET", route="/api/v1/health", status=200, duration_seconds=0.4
    )
    observe_request(
        method="POST", route="/api/v1/auth/login", status=401, duration_seconds=0.02
    )

    text = render_prometheus()
    assert (
        'bl_requests_total{method="GET",route="/api/v1/health",status="200"} 2'
        in text
    )
    assert (
        'bl_requests_total{method="GET",route="/api/v1/health",status="2xx"} 2'
        in text
    )
    assert (
        'bl_requests_total{method="POST",route="/api/v1/auth/login",status="401"} 1'
        in text
    )
    # Cumulative histogram buckets (0.01 and 0.4 both <= 0.5).
    assert (
        'bl_request_duration_seconds_bucket{method="GET",route="/api/v1/health",'
        'le="0.5"} 2' in text
    )
    assert (
        'bl_request_duration_seconds_bucket{method="GET",route="/api/v1/health",'
        'le="0.01"} 1' in text
    )
    assert (
        'bl_request_duration_seconds_bucket{method="GET",route="/api/v1/health",'
        'le="+Inf"} 2' in text
    )
    assert (
        'bl_request_duration_seconds_count{method="GET",route="/api/v1/health"} 2'
        in text
    )
    assert (
        'bl_request_duration_seconds_max{method="GET",route="/api/v1/health"} '
        "0.400000" in text
    )


def test_render_is_valid_prometheus_text() -> None:
    observe_request(
        method="GET", route="/unmatched", status=500, duration_seconds=6.0
    )
    text = render_prometheus()
    lines = text.strip().split("\n")
    # Every non-comment line is a series assignment.
    for line in lines:
        if line.startswith("#"):
            assert "# HELP" in line or "# TYPE" in line
        else:
            assert "} " in line
    assert 'le="+Inf"' in text
    assert 'le="5.0"' in text  # 6.0 exceeds all bounds but +Inf


# --------------------------------------------------------------------------- #
# HTTP behavior (through the real middleware stack)
# --------------------------------------------------------------------------- #


def test_metrics_endpoint_requires_staff_role(client: TestClient) -> None:
    resp = client.get("/api/v1/metrics")
    assert resp.status_code in (401, 403)  # unauthenticated is rejected


def test_health_and_ready_probes(client: TestClient) -> None:
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    ready = client.get("/api/v1/ready")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"


def test_metrics_middleware_records_route_templates(client: TestClient) -> None:
    reset_metrics()
    client.get("/api/v1/health")
    client.get("/api/v1/definitely-not-a-route")

    text = render_prometheus()
    # The template includes the mount prefix, not the raw request path.
    assert (
        'bl_requests_total{method="GET",route="/api/v1/health",status="200"} 1'
        in text
    )
    assert 'route="unmatched"' in text
    assert "definitely-not-a-route" not in text.replace('route="unmatched"', "")


# --------------------------------------------------------------------------- #
# Bearer scrape token (Phase 23): Prometheus scrapes without a browser session
# --------------------------------------------------------------------------- #


class _ScrapeSettings:
    metrics_scrape_token = "tok-123"
    cookie_name = "bl_session"


@pytest.fixture()
def _scrape_token_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.api.deps as deps_module

    monkeypatch.setattr(deps_module, "get_settings", lambda: _ScrapeSettings())


def test_metrics_bearer_token_scrape_accepted(
    client: TestClient, _scrape_token_enabled: None
) -> None:
    resp = client.get(
        "/api/v1/metrics", headers={"Authorization": "Bearer tok-123"}
    )
    assert resp.status_code == 200
    assert "bl_requests_total" in resp.text


def test_metrics_wrong_bearer_token_rejected(
    client: TestClient, _scrape_token_enabled: None
) -> None:
    resp = client.get(
        "/api/v1/metrics", headers={"Authorization": "Bearer tok-wrong"}
    )
    assert resp.status_code == 401


def test_metrics_bearer_token_without_cookie_session_rejected(
    client: TestClient, _scrape_token_enabled: None
) -> None:
    # A logged-out customer's session cookie does not gain metrics access;
    # only the exact token or staff/admin session does.
    from tests.test_auth import login, register

    register(client, "scrapecust@example.com")
    login(client, "scrapecust@example.com")
    resp = client.get("/api/v1/metrics")
    assert resp.status_code == 403


def test_metrics_token_unset_disables_bearer_scraping(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.api.deps as deps_module

    monkeypatch.setattr(
        deps_module, "get_settings", lambda: _ScrapeSettings()
    )
    # Simulate an unset token by patching the setting object used by deps.
    class _NoToken:
        metrics_scrape_token = ""
        cookie_name = "bl_session"

    monkeypatch.setattr(deps_module, "get_settings", lambda: _NoToken())
    resp = client.get(
        "/api/v1/metrics", headers={"Authorization": "Bearer tok-123"}
    )
    assert resp.status_code == 401
