"""Phase 63: usage metering HTTP surface."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    PASSWORD,
    STAFF,
    _catalog,
    _create_subscription,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

USAGE = "/api/v1/subscriptions/{subscription_id}/usage"
DAILY = "/api/v1/subscriptions/{subscription_id}/usage/daily"
SECOND_CUSTOMER = "second@example.com"


def _batch(*, quantity: int = 10, metric_key: str = "api.calls",
           occurred_at: str = "2026-06-30T10:00:00Z",
           idempotency_key: str | None = None) -> dict:
    sample: dict[str, object] = {
        "metric_key": metric_key,
        "quantity": quantity,
        "occurred_at": occurred_at,
    }
    if idempotency_key is not None:
        sample["idempotency_key"] = idempotency_key
    return {"samples": [sample]}


def _second_customer_id(client: TestClient) -> str:
    _login(client, ADMIN)
    created = client.post(
        "/api/v1/admin/users",
        json={
            "email": SECOND_CUSTOMER,
            "password": PASSWORD,
            "full_name": "Second",
            "role": "customer",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _subscription_for(client: TestClient, customer_id: str) -> dict:
    catalog = _catalog(client)
    response = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": customer_id,
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "tax_rate_id": catalog["tax_rate_id"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


# --------------------------------------------------------------------------- #
# Access control
# --------------------------------------------------------------------------- #


def test_usage_endpoints_require_authentication(client: TestClient) -> None:
    sub = _create_subscription(client)
    client.post("/api/v1/auth/logout")
    url = USAGE.format(subscription_id=sub["id"])
    assert client.post(url, json=_batch()).status_code == 401
    assert client.get(url).status_code == 401


def test_customer_reports_and_reads_their_own_usage(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)

    posted = client.post(USAGE.format(subscription_id=sub["id"]), json=_batch())
    assert posted.status_code == 200, posted.text
    assert posted.json() == {"accepted": 1, "duplicates": 0}

    summary = client.get(USAGE.format(subscription_id=sub["id"]))
    assert summary.status_code == 200, summary.text
    body = summary.json()
    assert body["subscription_id"] == sub["id"]
    assert body["metrics"] == [
        {
            "metric_key": "api.calls",
            "quantity": 10,
            "events": 1,
            "first_occurred_at": "2026-06-30T10:00:00Z",
            "last_occurred_at": "2026-06-30T10:00:00Z",
        }
    ]


def test_staff_may_report_for_any_customer(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, STAFF)
    response = client.post(USAGE.format(subscription_id=sub["id"]), json=_batch())
    assert response.status_code == 200, response.text
    assert response.json()["accepted"] == 1


def test_customer_cannot_touch_another_customers_usage(client: TestClient) -> None:
    other_id = _second_customer_id(client)
    other_sub = _subscription_for(client, other_id)
    _login(client, CUSTOMER)

    url = USAGE.format(subscription_id=other_sub["id"])
    assert client.post(url, json=_batch()).status_code == 403
    assert client.get(url).status_code == 403


def test_unknown_subscription_is_a_404(client: TestClient) -> None:
    _login(client, STAFF)
    response = client.post(
        USAGE.format(subscription_id=uuid.uuid4()), json=_batch()
    )
    assert response.status_code == 404


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "payload",
    [
        {"samples": []},
        _batch(quantity=0),
        _batch(quantity=-1),
        _batch(metric_key="Has Space"),
        _batch(occurred_at="2026-06-30T10:00:00"),  # naive
    ],
)
def test_invalid_payloads_are_rejected(
    client: TestClient, payload: dict
) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    response = client.post(USAGE.format(subscription_id=sub["id"]), json=payload)
    assert response.status_code == 422, response.text


def test_future_usage_is_rejected(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    ahead = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    response = client.post(
        USAGE.format(subscription_id=sub["id"]), json=_batch(occurred_at=ahead)
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unprocessable"


# --------------------------------------------------------------------------- #
# Idempotency and aggregation
# --------------------------------------------------------------------------- #


def test_replay_reports_duplicates_without_double_counting(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    url = USAGE.format(subscription_id=sub["id"])
    payload = _batch(idempotency_key="event-1")

    assert client.post(url, json=payload).json() == {"accepted": 1, "duplicates": 0}
    assert client.post(url, json=payload).json() == {"accepted": 0, "duplicates": 1}

    quantity = client.get(url).json()["metrics"][0]["quantity"]
    assert quantity == 10


def test_metric_keys_are_normalized_by_the_api(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    url = USAGE.format(subscription_id=sub["id"])
    client.post(url, json=_batch(metric_key=" API.Calls "))
    metrics = client.get(url).json()["metrics"]
    assert [metric["metric_key"] for metric in metrics] == ["api.calls"]


def test_summary_filters_by_metric_and_window(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    url = USAGE.format(subscription_id=sub["id"])
    client.post(
        url,
        json={
            "samples": [
                {"metric_key": "api.calls", "quantity": 10,
                 "occurred_at": "2026-06-28T10:00:00Z"},
                {"metric_key": "storage.gb", "quantity": 2,
                 "occurred_at": "2026-06-29T10:00:00Z"},
                {"metric_key": "api.calls", "quantity": 5,
                 "occurred_at": "2026-06-30T10:00:00Z"},
            ]
        },
    )

    filtered = client.get(
        url,
        params={
            "metric_key": "API.CALLS",
            "since": "2026-06-29T00:00:00Z",
            "until": "2026-06-30T23:59:59Z",
        },
    )
    assert filtered.status_code == 200, filtered.text
    assert [
        (metric["metric_key"], metric["quantity"], metric["events"])
        for metric in filtered.json()["metrics"]
    ] == [("api.calls", 5, 1)]


def test_daily_series_returns_utc_days(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    client.post(
        USAGE.format(subscription_id=sub["id"]),
        json={
            "samples": [
                {"metric_key": "api.calls", "quantity": 3,
                 "occurred_at": "2026-06-29T23:30:00Z"},
                {"metric_key": "api.calls", "quantity": 4,
                 "occurred_at": "2026-06-30T00:30:00Z"},
            ]
        },
    )
    response = client.get(
        DAILY.format(subscription_id=sub["id"]),
        params={
            "metric_key": "api.calls",
            "since": "2026-06-29T00:00:00Z",
            "until": "2026-06-30T23:59:59Z",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [(row["day"], row["quantity"], row["events"]) for row in body["days"]] == [
        ("2026-06-29", 3, 1),
        ("2026-06-30", 4, 1),
    ]


def test_daily_series_requires_an_explicit_window(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    response = client.get(
        DAILY.format(subscription_id=sub["id"]), params={"metric_key": "api.calls"}
    )
    assert response.status_code == 422


def test_daily_series_rejects_an_inverted_window(client: TestClient) -> None:
    sub = _create_subscription(client)
    _login(client, CUSTOMER)
    response = client.get(
        DAILY.format(subscription_id=sub["id"]),
        params={
            "metric_key": "api.calls",
            "since": "2026-06-30T00:00:00Z",
            "until": "2026-06-29T00:00:00Z",
        },
    )
    assert response.status_code == 422
