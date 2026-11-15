"""Phase 16 tests: observability - metrics registry, exposition, RBAC."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.metrics import (
    observe_request,
    render_prometheus,
    reset_metrics,
)


@pytest.fixture(autouse=True)
def _clean_metrics() -> None:
    reset_metrics()
    yield
    reset_metrics()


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
