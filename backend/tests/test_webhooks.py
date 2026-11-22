"""Phase 52: outbound customer webhooks - delivery, signing, retries, privacy.

A real loopback HTTP server is used as the customer endpoint, so the tests
exercise the same httpx path production uses rather than a mocked transport.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.crypto import encrypt_secret
from app.core.db import get_session_factory
from app.core.errors import ValidationError
from app.core.security import hash_password
from app.models.user import User, UserRole
from app.models.webhooks import (
    WebhookDelivery,
    WebhookDeliveryStatus,
    WebhookEndpoint,
    WebhookEvent,
)
from app.services.webhooks import (
    MAX_ATTEMPTS,
    deliver_due,
    purge_webhook_history,
    validate_webhook_url,
    verify_signature,
)

ADMIN = "admin@example.com"
STAFF = "staff@example.com"
CUSTOMER = "customer@example.com"
OTHER = "other@example.com"
PASSWORD = "Str0ng!Pass"


# --------------------------------------------------------------------------- #
# Local HTTP sink
# --------------------------------------------------------------------------- #


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        self.server.requests.append(  # type: ignore[attr-defined]
            {
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            }
        )
        status = self.server.response_status  # type: ignore[attr-defined]
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: object) -> None:  # silence test output
        return


@pytest.fixture()
def sink() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.requests = []  # type: ignore[attr-defined]
    server.response_status = 204  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _sink_url(sink: ThreadingHTTPServer, path: str = "/hook") -> str:
    return f"http://127.0.0.1:{sink.server_port}{path}"


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #


@pytest.fixture()
def seeded(client: TestClient) -> None:
    session = get_session_factory()()
    try:
        session.add_all(
            [
                User(email=ADMIN, password_hash=hash_password(PASSWORD),
                     full_name="Admin", role=UserRole.admin),
                User(email=STAFF, password_hash=hash_password(PASSWORD),
                     full_name="Staff", role=UserRole.staff),
                User(email=CUSTOMER, password_hash=hash_password(PASSWORD),
                     full_name="Customer", role=UserRole.customer),
                User(email=OTHER, password_hash=hash_password(PASSWORD),
                     full_name="Other", role=UserRole.customer),
            ]
        )
        session.commit()
    finally:
        session.close()


def _login(client: TestClient, email: str = ADMIN) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text


def _user_id(client: TestClient, email: str) -> str:
    _login(client)
    return next(
        user for user in client.get("/api/v1/admin/users").json() if user["email"] == email
    )["id"]


def _catalog_and_subscription(client: TestClient, *, customer_email: str = CUSTOMER) -> dict:
    _login(client)
    product = client.post("/api/v1/products", json={"name": "Webhook Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": "month", "interval_count": 1},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 999_00},
    ).json()
    customer_id = _user_id(client, customer_email)
    subscription = client.post(
        "/api/v1/subscriptions",
        json={"customer_id": customer_id, "plan_id": plan["id"], "price_id": price["id"]},
    )
    assert subscription.status_code == 201, subscription.text
    return {"customer_id": customer_id, "subscription": subscription.json()}


def _create_endpoint(
    client: TestClient,
    *,
    url: str,
    events: list[str],
    customer_id: str | None = None,
    expect: int = 201,
) -> dict:
    _login(client)
    params = {"customer_id": customer_id} if customer_id else {}
    resp = client.post(
        "/api/v1/webhook-endpoints",
        params=params,
        json={"url": url, "events": events},
    )
    assert resp.status_code == expect, resp.text
    return resp.json()


def _deliveries(client: TestClient, endpoint_id: str) -> list[dict]:
    resp = client.get(f"/api/v1/webhook-endpoints/{endpoint_id}/deliveries")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _deliver_now() -> dict:
    session = get_session_factory()()
    try:
        return deliver_due(session)
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Endpoint management
# --------------------------------------------------------------------------- #


def test_endpoint_secret_is_shown_once_and_url_is_unique(
    client: TestClient, seeded: None, sink: ThreadingHTTPServer
) -> None:
    customer_id = _user_id(client, CUSTOMER)
    url = _sink_url(sink)
    created = _create_endpoint(
        client, url=url, events=["invoice.created"], customer_id=customer_id
    )
    assert created["secret"]
    assert created["url"] == url
    assert "secret" not in _create_endpoint(
        client, url=url, events=["invoice.paid"], customer_id=customer_id, expect=409
    )

    endpoints = client.get(
        "/api/v1/webhook-endpoints", params={"customer_id": customer_id}
    ).json()
    assert endpoints[0]["id"] == created["id"]
    assert "secret" not in endpoints[0]
    # The plaintext secret is never persisted.
    session = get_session_factory()()
    try:
        stored = session.get(WebhookEndpoint, uuid.UUID(created["id"]))
        assert stored is not None
        assert stored.secret_encrypted != created["secret"]
    finally:
        session.close()

    rotated = client.post(f"/api/v1/webhook-endpoints/{created['id']}/rotate-secret")
    assert rotated.status_code == 200
    assert rotated.json()["secret"] != created["secret"]


def test_endpoint_access_is_tenant_scoped(
    client: TestClient, seeded: None, sink: ThreadingHTTPServer
) -> None:
    customer_id = _user_id(client, CUSTOMER)
    created = _create_endpoint(
        client, url=_sink_url(sink), events=["*"], customer_id=customer_id
    )

    _login(client, OTHER)
    assert client.get(f"/api/v1/webhook-endpoints/{created['id']}").status_code == 403
    assert client.get("/api/v1/webhook-endpoints").json() == []
    # A customer naming another customer is scoped to themself.
    assert client.get(
        "/api/v1/webhook-endpoints", params={"customer_id": customer_id}
    ).json() == []

    _login(client, CUSTOMER)
    assert [e["id"] for e in client.get("/api/v1/webhook-endpoints").json()] == [
        created["id"]
    ]


def test_invalid_urls_and_events_are_rejected(
    client: TestClient, seeded: None
) -> None:
    customer_id = _user_id(client, CUSTOMER)
    _login(client)

    def create(body: dict) -> int:
        return client.post(
            "/api/v1/webhook-endpoints",
            params={"customer_id": customer_id},
            json=body,
        ).status_code

    assert create({"url": "ftp://example.com/hook", "events": ["*"]}) == 400
    assert create({"url": "https://user:pass@example.com/hook", "events": ["*"]}) == 400
    assert create({"url": "https://example.com/hook", "events": ["unknown.event"]}) == 400
    assert create({"url": "https://example.com/hook", "events": []}) == 422


def test_ssrf_guard_blocks_private_and_non_https_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Production:
        app_env = "production"
        webhook_allow_private_hosts = False

    monkeypatch.setattr("app.services.webhooks.get_settings", lambda: _Production())

    with pytest.raises(ValidationError):
        validate_webhook_url("http://127.0.0.1/hook")
    with pytest.raises(ValidationError):
        validate_webhook_url("http://localhost/hook")
    with pytest.raises(ValidationError):
        validate_webhook_url("http://example.com/hook")
    # The same public https URL is accepted.
    assert validate_webhook_url("https://example.com/hook") == "https://example.com/hook"


# --------------------------------------------------------------------------- #
# Emission and signed delivery
# --------------------------------------------------------------------------- #


def test_events_are_signed_and_delivered(
    client: TestClient, seeded: None, sink: ThreadingHTTPServer
) -> None:
    customer_id = _user_id(client, CUSTOMER)
    created = _create_endpoint(
        client, url=_sink_url(sink), events=["*"], customer_id=customer_id
    )
    _catalog_and_subscription(client)

    pending = _deliveries(client, created["id"])
    assert {item["event_type"] for item in pending} == {
        "subscription.created",
        "invoice.created",
    }
    assert {item["status"] for item in pending} == {"pending"}

    stats = client.post("/api/v1/admin/webhooks/deliver")
    assert stats.status_code == 200, stats.text
    assert stats.json()["succeeded"] == 2

    assert len(sink.requests) == 2
    for request in sink.requests:
        body = request["body"]
        payload = json.loads(body)
        assert payload["type"] == request["headers"]["x-brightloop-event"]
        assert payload["id"] == payload["data"].get("id", payload["id"])
        assert verify_signature(
            secret=created["secret"],
            body=body,
            header=request["headers"]["x-brightloop-signature"],
        )
        # Tampering invalidates the signature.
        assert not verify_signature(
            secret=created["secret"],
            body=body + b" ",
            header=request["headers"]["x-brightloop-signature"],
        )

    done = _deliveries(client, created["id"])
    assert {item["status"] for item in done} == {"succeeded"}
    assert all(item["response_status"] == 204 for item in done)
    assert all(item["attempts"] == 1 for item in done)


def test_event_filter_delivers_only_subscribed_types(
    client: TestClient, seeded: None, sink: ThreadingHTTPServer
) -> None:
    customer_id = _user_id(client, CUSTOMER)
    created = _create_endpoint(
        client, url=_sink_url(sink), events=["invoice.paid"], customer_id=customer_id
    )
    data = _catalog_and_subscription(client)
    assert _deliveries(client, created["id"]) == []

    _login(client)
    invoice = client.get(
        "/api/v1/invoices", params={"subscription_id": data["subscription"]["id"]}
    ).json()[0]
    paid = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"]},
    )
    assert paid.status_code == 201, paid.text

    deliveries = _deliveries(client, created["id"])
    assert [item["event_type"] for item in deliveries] == ["invoice.paid"]
    assert client.post("/api/v1/admin/webhooks/deliver").json()["succeeded"] == 1
    assert json.loads(sink.requests[0]["body"])["data"]["status"] == "paid"


def test_payment_and_refund_events_are_emitted(
    client: TestClient, seeded: None, sink: ThreadingHTTPServer
) -> None:
    customer_id = _user_id(client, CUSTOMER)
    created = _create_endpoint(
        client,
        url=_sink_url(sink),
        events=["payment.recorded", "invoice.paid", "refund.recorded"],
        customer_id=customer_id,
    )
    data = _catalog_and_subscription(client)
    invoice = client.get(
        "/api/v1/invoices", params={"subscription_id": data["subscription"]["id"]}
    ).json()[0]
    payment = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"]},
    )
    assert payment.status_code == 201
    refund = client.post(
        f"/api/v1/invoices/{invoice['id']}/refunds",
        json={"amount_minor": 100, "reason": "goodwill"},
    )
    assert refund.status_code == 201, refund.text

    types = [item["event_type"] for item in _deliveries(client, created["id"])]
    assert sorted(types) == ["invoice.paid", "payment.recorded", "refund.recorded"]


# --------------------------------------------------------------------------- #
# Retries, dead-letter, replay, retention
# --------------------------------------------------------------------------- #


def test_failed_delivery_retries_with_backoff_and_stops_when_dead(
    client: TestClient, seeded: None, sink: ThreadingHTTPServer
) -> None:
    customer_id = _user_id(client, CUSTOMER)
    created = _create_endpoint(
        client, url=_sink_url(sink), events=["subscription.created"],
        customer_id=customer_id,
    )
    _catalog_and_subscription(client)

    sink.response_status = 500  # type: ignore[attr-defined]
    first = _deliver_now()
    assert first == {"claimed": 1, "succeeded": 0, "retried": 1, "dead": 0}
    delivery = _deliveries(client, created["id"])[0]
    assert delivery["status"] == "pending"
    assert delivery["attempts"] == 1
    assert delivery["response_status"] == 500

    # Not due yet: the exponential backoff is real, not a hot loop.
    assert _deliver_now()["claimed"] == 0

    session = get_session_factory()()
    try:
        later = datetime.now(UTC) + timedelta(minutes=5)
        stats = deliver_due(session, now=later)
        assert stats["retried"] == 1
        row = session.get(WebhookDelivery, uuid.UUID(delivery["id"]))
        assert row is not None and row.attempts == 2
        row.attempts = MAX_ATTEMPTS - 1
        row.available_at = datetime.now(UTC)
        session.commit()
    finally:
        session.close()

    dead = _deliver_now()
    assert dead["dead"] == 1
    final = _deliveries(client, created["id"])[0]
    assert final["status"] == "dead"
    assert final["attempts"] == MAX_ATTEMPTS

    # Operators (and the customer) can replay a dead delivery.
    replayed = client.post(f"/api/v1/webhook-endpoints/deliveries/{final['id']}/replay")
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["status"] == "pending"
    assert replayed.json()["attempts"] == 0

    sink.response_status = 200  # type: ignore[attr-defined]
    assert _deliver_now()["succeeded"] == 1
    assert _deliveries(client, created["id"])[0]["status"] == "succeeded"


def test_replay_is_tenant_scoped(
    client: TestClient, seeded: None, sink: ThreadingHTTPServer
) -> None:
    customer_id = _user_id(client, CUSTOMER)
    created = _create_endpoint(
        client, url=_sink_url(sink), events=["subscription.created"],
        customer_id=customer_id,
    )
    _catalog_and_subscription(client)
    delivery_id = _deliveries(client, created["id"])[0]["id"]

    _login(client, OTHER)
    resp = client.post(f"/api/v1/webhook-endpoints/deliveries/{delivery_id}/replay")
    assert resp.status_code == 403


def test_retention_purges_only_terminal_history(client: TestClient) -> None:
    session = get_session_factory()()
    try:
        customer = User(
            email="retention@example.com",
            password_hash=hash_password(PASSWORD),
            full_name="R",
            role=UserRole.customer,
        )
        session.add(customer)
        session.flush()
        endpoint = WebhookEndpoint(
            customer_id=customer.id,
            url="https://example.com/hook",
            events=["*"],
            secret_encrypted=encrypt_secret("s3cret"),
        )
        session.add(endpoint)
        session.flush()
        old = datetime.now(UTC) - timedelta(days=90)
        done_event = WebhookEvent(
            customer_id=customer.id, type="invoice.paid", payload={"id": "done"},
            created_at=old,
        )
        live_event = WebhookEvent(
            customer_id=customer.id, type="invoice.created", payload={"id": "live"},
            created_at=old,
        )
        session.add_all([done_event, live_event])
        session.flush()
        session.add_all(
            [
                WebhookDelivery(
                    event_id=done_event.id, endpoint_id=endpoint.id,
                    status=WebhookDeliveryStatus.succeeded, created_at=old,
                ),
                WebhookDelivery(
                    event_id=live_event.id, endpoint_id=endpoint.id,
                    status=WebhookDeliveryStatus.pending, created_at=old,
                ),
            ]
        )
        session.commit()

        counts = purge_webhook_history(session, now=datetime.now(UTC))
        session.commit()
        assert counts == {"deliveries": 1, "events": 1}
        assert session.scalar(select(func.count()).select_from(WebhookEvent)) == 1
        assert session.scalar(
            select(func.count()).select_from(WebhookDelivery)
        ) == 1
    finally:
        session.rollback()
        session.close()


def test_signature_rejects_stale_and_malformed_headers() -> None:
    secret = "whsec_test"
    body = b'{"hello":"world"}'
    now = datetime.now(UTC)
    from app.services.webhooks import _signature

    header = _signature(secret, int(now.timestamp()), body)
    assert verify_signature(secret=secret, body=body, header=header, now=now)
    assert not verify_signature(
        secret=secret, body=body, header=header,
        now=now + timedelta(seconds=301),
    )
    assert not verify_signature(secret=secret, body=body, header="nonsense")
    assert not verify_signature(
        secret="wrong", body=body, header=header, now=now
    )


# --------------------------------------------------------------------------- #
# Privacy
# --------------------------------------------------------------------------- #


def test_erasure_removes_webhook_configuration_and_history(
    client: TestClient, seeded: None, sink: ThreadingHTTPServer
) -> None:
    customer_id = _user_id(client, CUSTOMER)
    created = _create_endpoint(
        client, url=_sink_url(sink), events=["*"], customer_id=customer_id
    )
    _catalog_and_subscription(client)
    assert _deliveries(client, created["id"])

    _login(client, CUSTOMER)
    erased = client.post("/api/v1/me/erasure")
    assert erased.status_code == 200, erased.text

    session = get_session_factory()()
    try:
        customer = session.get(User, uuid.UUID(customer_id))
        assert customer is not None
        for model in (WebhookEndpoint, WebhookEvent, WebhookDelivery):
            assert session.scalar(select(func.count()).select_from(model)) == 0
    finally:
        session.close()
