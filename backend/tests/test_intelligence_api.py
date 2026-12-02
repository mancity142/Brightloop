"""Phase 62: Billing Intelligence admin endpoints."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    CUSTOMER,
    STAFF,
    _create_subscription,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

ANOMALIES = "/api/v1/admin/anomalies"
FORECAST = "/api/v1/admin/forecast"
COPILOT = "/api/v1/admin/copilot/ask"


def test_intelligence_endpoints_require_authentication(client: TestClient) -> None:
    assert client.get(ANOMALIES).status_code == 401
    assert client.get(FORECAST).status_code == 401
    assert client.post(COPILOT, json={"question": "What is our MRR?"}).status_code == 401


def test_intelligence_endpoints_reject_customers(client: TestClient) -> None:
    _login(client, CUSTOMER)
    assert client.get(ANOMALIES).status_code == 403
    assert client.get(FORECAST).status_code == 403
    assert client.post(COPILOT, json={"question": "What is our MRR?"}).status_code == 403


def test_staff_reads_anomaly_report(client: TestClient) -> None:
    _create_subscription(client)
    _login(client, STAFF)
    response = client.get(ANOMALIES)
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"as_of", "lookback_days", "flags", "counts", "total"}
    assert body["lookback_days"] == 30
    assert body["total"] == 0
    assert body["flags"] == []


def test_staff_reads_forecast_report(client: TestClient) -> None:
    subscription = _create_subscription(client)
    _login(client, STAFF)
    response = client.get(FORECAST)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [horizon["days"] for horizon in body["horizons"]] == [30, 60, 90]
    monthly = int(subscription["unit_amount_minor"]) * int(subscription["quantity"])
    assert body["current_mrr_by_currency"] == [
        {"currency": "INR", "amount_minor": monthly}
    ]
    assert set(body["basis"]) >= {
        "billable_subscriptions",
        "scheduled_cancellations",
        "past_due_invoices",
        "method",
        "plan_change_history",
    }
    assert body["plan_change_activity"]["changes_in_window"] == 0
    assert body["plan_change_activity"]["run_rate"]["available"] is False
    for horizon in body["horizons"]:
        assert horizon["run_rate_scenario_by_currency"] is None


def test_copilot_answers_with_read_only_tools(client: TestClient) -> None:
    _create_subscription(client)
    _login(client, STAFF)
    response = client.post(COPILOT, json={"question": "What is our MRR?"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "deterministic"
    assert [call["tool"] for call in body["tool_calls"]] == ["forecast"]
    assert isinstance(body["answer"], str) and body["answer"]


def test_copilot_rejects_an_empty_question(client: TestClient) -> None:
    _login(client, STAFF)
    assert client.post(COPILOT, json={"question": ""}).status_code == 422
