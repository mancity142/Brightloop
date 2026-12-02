"""Phase 62: read-only Billing Copilot (no LLM required)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.db import get_session_factory
from app.models.invoices import Invoice
from app.models.subscriptions import Subscription
from app.services.copilot_service import (
    CopilotService,
    DeterministicProvider,
    ToolInvocation,
    ToolResult,
    read_only_session,
)
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    _create_subscription,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")


class _HallucinatingProvider:
    """Pretends to be an LLM that asks for a tool that does not exist."""

    name = "hallucinating"

    def plan(self, question: str, tools: list[Any]) -> list[ToolInvocation]:
        return [ToolInvocation("drop_all_tables", {})]

    def compose(self, question: str, results: list[ToolResult]) -> str:
        return "I could not read anything."


def test_read_only_session_rejects_writes(client: TestClient) -> None:
    with pytest.raises(SQLAlchemyError), read_only_session() as session:
        session.execute(text("CREATE TABLE copilot_must_fail (id int)"))


def test_mrr_question_routes_to_the_forecast_tool(client: TestClient) -> None:
    _create_subscription(client)
    answer = CopilotService(provider=DeterministicProvider()).ask("What is our MRR?")
    assert answer["provider"] == "deterministic"
    assert [call["tool"] for call in answer["tool_calls"]] == ["forecast"]
    assert "MRR" in answer["answer"]


def test_overdue_question_routes_to_the_overdue_tool(client: TestClient) -> None:
    _create_subscription(client)
    answer = CopilotService(provider=DeterministicProvider()).ask(
        "Which invoices are overdue?"
    )
    assert [call["tool"] for call in answer["tool_calls"]] == ["overdue_invoices"]
    assert "overdue" in answer["answer"].lower()


def _mark_cancelling(sub: dict) -> None:
    session = get_session_factory()()
    try:
        subscription = session.get(Subscription, uuid.UUID(sub["id"]))
        assert subscription is not None
        subscription.cancel_at_period_end = True
        invoice = session.scalars(
            select(Invoice).where(
                Invoice.subscription_id == uuid.UUID(sub["id"])
            )
        ).first()
        assert invoice is not None
        invoice.due_date = datetime.now(UTC) + timedelta(days=30)
        session.commit()
    finally:
        session.close()


def test_churn_question_routes_to_the_churn_tool(client: TestClient) -> None:
    sub = _create_subscription(client)
    _mark_cancelling(sub)
    answer = CopilotService(provider=DeterministicProvider()).ask(
        "Which customers are at risk of churning?"
    )
    assert [call["tool"] for call in answer["tool_calls"]] == ["churn_risk"]
    assert "55" in answer["answer"]
    assert "at_risk" in answer["answer"]


def test_churn_question_can_name_one_customer(client: TestClient) -> None:
    sub = _create_subscription(client)
    _mark_cancelling(sub)
    answer = CopilotService(provider=DeterministicProvider()).ask(
        f"What is the churn risk for customer {sub['customer_id']}?"
    )
    call = answer["tool_calls"][0]
    assert call["tool"] == "churn_risk"
    assert call["arguments"] == {"customer_id": sub["customer_id"]}
    assert "score 55" in answer["answer"]


def test_unknown_question_uses_the_default_read_only_tools(client: TestClient) -> None:
    _create_subscription(client)
    answer = CopilotService(provider=DeterministicProvider()).ask("Hello there")
    assert {call["tool"] for call in answer["tool_calls"]} == {
        "revenue_summary",
        "overdue_invoices",
    }


def test_customer_question_requires_a_parseable_id(client: TestClient) -> None:
    sub = _create_subscription(client)
    answer = CopilotService(provider=DeterministicProvider()).ask(
        f"Show the account for customer {sub['customer_id']}"
    )
    assert [call["tool"] for call in answer["tool_calls"]] == ["customer_summary"]
    assert sub["customer_id"] in answer["answer"] or "Customer" in answer["answer"]


def test_unknown_tool_is_skipped_not_executed(client: TestClient) -> None:
    _create_subscription(client)
    answer = CopilotService(provider=_HallucinatingProvider()).ask("drop everything")
    assert answer["tool_calls"] == []
    assert answer["answer"] == "I could not read anything."


def test_missing_dunning_history_is_reported_as_nothing(client: TestClient) -> None:
    _create_subscription(client)
    answer = CopilotService(provider=DeterministicProvider()).ask(
        "Any duplicate charges or anomalies?"
    )
    assert [call["tool"] for call in answer["tool_calls"]] == ["anomalies"]
    assert "No billing anomalies" in answer["answer"]
