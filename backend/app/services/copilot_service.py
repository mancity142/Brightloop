"""Read-only Billing Copilot (Phase 62).

The copilot answers operational questions by *calling typed tools*, never by
writing SQL from user input and never by touching a mutable session:

- every tool argument is a Pydantic model, so the model can only ask for
  whitelisted, validated inputs;
- the tools run inside a Postgres ``READ ONLY`` transaction, so even a
  compromised or hallucinating provider cannot mutate the ledger (Postgres
  rejects the statement, the transaction rolls back);
- the default provider is deterministic keyword routing, so tests and CI
  need no LLM, no network and no API key. An OpenAI-compatible endpoint can
  be configured (``COPILOT_BASE_URL`` + ``COPILOT_API_KEY``); any failure
  falls back to the deterministic answer instead of failing the request.

The copilot is advisory: it reports committed figures and never issues
invoices, refunds, dunning steps or status changes.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import structlog
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.db import get_session_factory
from app.models.invoices import Invoice, InvoiceStatus
from app.services.analytics_service import AnalyticsService
from app.services.anomaly_service import AnomalyService
from app.services.churn_service import ChurnService
from app.services.customer360_service import Customer360Service
from app.services.forecast_service import ForecastService
from app.services.recovery import RecoveryService

logger = structlog.get_logger(__name__)

MAX_TOOL_CALLS = 3


@contextmanager
def read_only_session() -> Iterator[Session]:
    """A session whose transaction Postgres refuses to write to.

    ``SET TRANSACTION READ ONLY`` must be the first statement of the
    transaction; SQLAlchemy autobegins on the execute, so it is. The session
    is rolled back on exit regardless of outcome - a read-only session has
    nothing to commit.
    """
    session = get_session_factory()()
    try:
        session.execute(text("SET TRANSACTION READ ONLY"))
        yield session
    finally:
        session.rollback()
        session.close()


# -- typed tool arguments ----------------------------------------------------


class RevenueArgs(BaseModel):
    """No filters: the snapshot is already currency-partitioned."""


class OverdueArgs(BaseModel):
    limit: int = Field(default=5, ge=1, le=20)


class AnomalyArgs(BaseModel):
    limit: int = Field(default=5, ge=1, le=20)


class ForecastArgs(BaseModel):
    """No filters: 30/60/90 days are fixed."""


class CustomerArgs(BaseModel):
    customer_id: uuid.UUID


class ChurnArgs(BaseModel):
    limit: int = Field(default=5, ge=1, le=20)
    customer_id: uuid.UUID | None = None


class DeclineRecoveryArgs(BaseModel):
    window_days: int = Field(default=30, ge=1, le=365)
    recovery_window_days: int = Field(default=30, ge=1, le=180)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[Session, Any], dict[str, Any]]

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.args_model.model_json_schema(),
        }


@dataclass(frozen=True)
class ToolInvocation:
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool": self.name,
            "arguments": self.arguments,
            "result": self.result,
        }


# -- handlers (read-only) ----------------------------------------------------


def _revenue_summary(session: Session, _args: RevenueArgs) -> dict[str, Any]:
    snapshot = AnalyticsService(session).snapshot()
    return {
        "as_of": snapshot["as_of"],
        "mrr_by_currency": snapshot["mrr_by_currency"],
        "collected_this_month_by_currency": snapshot["revenue_this_month_by_currency"],
        "refunds_this_month_by_currency": snapshot["refunds_this_month_by_currency"],
        "open_receivables_by_currency": snapshot["open_receivables_by_currency"],
        "overdue_invoices": snapshot["overdue_invoices"],
    }


def _overdue_invoices(session: Session, args: OverdueArgs) -> dict[str, Any]:
    now = utcnow()
    rows = session.execute(
        select(
            Invoice.number,
            Invoice.customer_id,
            Invoice.currency,
            Invoice.total_minor,
            Invoice.amount_paid_minor,
            Invoice.due_date,
        )
        .where(
            Invoice.status == InvoiceStatus.open,
            Invoice.due_date < now,
        )
        .order_by(Invoice.due_date)
        .limit(args.limit)
    ).all()
    return {
        "invoices": [
            {
                "number": number,
                "customer_id": str(customer_id),
                "currency": currency,
                "remaining_minor": int(total) - int(paid),
                "due_date": due.isoformat(),
                "days_overdue": (now - due).days,
            }
            for number, customer_id, currency, total, paid, due in rows
        ]
    }


def _anomalies(session: Session, args: AnomalyArgs) -> dict[str, Any]:
    report = AnomalyService(session).detect()
    return {
        "as_of": report["as_of"],
        "total": report["total"],
        "counts": report["counts"],
        "flags": report["flags"][: args.limit],
    }


def _forecast(session: Session, _args: ForecastArgs) -> dict[str, Any]:
    return ForecastService(session).forecast()


def _customer_summary(session: Session, args: CustomerArgs) -> dict[str, Any]:
    overview = Customer360Service(session).overview(args.customer_id)
    return {
        "customer": {
            "id": str(overview.customer.id),
            "email": overview.customer.email,
            "full_name": overview.customer.full_name,
        },
        "totals": overview.totals.model_dump(),
        "active_subscriptions": [
            {
                "plan_name": row.plan_name,
                "status": row.status.value,
                "currency": row.currency,
                "unit_amount_minor": row.unit_amount_minor,
            }
            for row in overview.subscriptions
        ],
    }


def _churn_risk(session: Session, args: ChurnArgs) -> dict[str, Any]:
    service = ChurnService(session)
    if args.customer_id is not None:
        risk = service.risk_for_customer(args.customer_id)
        risk_rows = [] if risk is None else [risk.as_dict()]
        counts = service.tier_counts([] if risk is None else [risk])
        return {
            "as_of": service.as_of.isoformat(),
            "total": len(risk_rows),
            "counts": counts,
            "risks": risk_rows,
        }
    risks = service.score_all()
    return {
        "as_of": service.as_of.isoformat(),
        "total": len(risks),
        "counts": service.tier_counts(risks),
        "risks": [risk.as_dict() for risk in risks[: args.limit]],
    }


def _decline_recovery(
    session: Session, args: DeclineRecoveryArgs
) -> dict[str, Any]:
    return RecoveryService(session).report(
        window_days=args.window_days,
        recovery_window_days=args.recovery_window_days,
    ).as_dict()


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="revenue_summary",
        description=(
            "Current MRR, collected revenue this month, refunds this month, "
            "open receivables and overdue invoice count, by currency."
        ),
        args_model=RevenueArgs,
        handler=_revenue_summary,
    ),
    ToolSpec(
        name="overdue_invoices",
        description="The most overdue open invoices with their remaining balance.",
        args_model=OverdueArgs,
        handler=_overdue_invoices,
    ),
    ToolSpec(
        name="anomalies",
        description="Detected invoice spikes, duplicate charges and refund anomalies.",
        args_model=AnomalyArgs,
        handler=_anomalies,
    ),
    ToolSpec(
        name="forecast",
        description="30/60/90-day MRR projection and expected dunning recovery.",
        args_model=ForecastArgs,
        handler=_forecast,
    ),
    ToolSpec(
        name="customer_summary",
        description="Totals and active plans for one customer id.",
        args_model=CustomerArgs,
        handler=_customer_summary,
    ),
    ToolSpec(
        name="churn_risk",
        description=(
            "Explainable churn risk: score 0-100, tier, contributing factors "
            "and a suggested action, for all customers or one customer id."
        ),
        args_model=ChurnArgs,
        handler=_churn_risk,
    ),
    ToolSpec(
        name="decline_recovery",
        description=(
            "Payment decline recovery by class (soft/hard/no_retry) and code: "
            "declines, recovered attempts, recovery rate and median days, plus "
            "the observed dunning comparison."
        ),
        args_model=DeclineRecoveryArgs,
        handler=_decline_recovery,
    ),
)

_SPECS = {tool.name: tool for tool in TOOLS}


# -- providers ---------------------------------------------------------------


class CopilotProvider(Protocol):
    name: str

    def plan(self, question: str, tools: list[ToolSpec]) -> list[ToolInvocation]: ...

    def compose(self, question: str, results: list[ToolResult]) -> str: ...


class DeterministicProvider:
    """Keyword routing with templated answers - no model, fully reproducible."""

    name = "deterministic"

    def plan(self, question: str, tools: list[ToolSpec]) -> list[ToolInvocation]:
        text_lower = question.lower()
        chosen: list[str] = []
        if any(word in text_lower for word in ("forecast", "projection", "mrr")):
            chosen.append("forecast")
        if any(word in text_lower for word in ("anomal", "duplicate", "spike", "fraud")):
            chosen.append("anomalies")
        if any(
            word in text_lower
            for word in ("declin", "recover", "retry", "dunning")
        ):
            return [ToolInvocation("decline_recovery", {})]
        if any(word in text_lower for word in ("overdue", "past due", "dun", "collect")):
            chosen.append("overdue_invoices")
        if any(
            word in text_lower
            for word in ("churn", "at risk", "retention", "cancel")
        ):
            customer_id = _first_uuid(question)
            arguments = (
                {"customer_id": str(customer_id)}
                if customer_id is not None
                else {}
            )
            return [ToolInvocation("churn_risk", arguments)]
        if any(word in text_lower for word in ("customer", "account", "subscriber")):
            customer_id = _first_uuid(question)
            if customer_id is not None:
                return [ToolInvocation("customer_summary", {"customer_id": str(customer_id)})]
        if not chosen:
            chosen = ["revenue_summary", "overdue_invoices"]
        return [ToolInvocation(name, {}) for name in chosen[:MAX_TOOL_CALLS]]

    def compose(self, question: str, results: list[ToolResult]) -> str:
        lines: list[str] = []
        for item in results:
            if item.name == "revenue_summary":
                lines.append(_describe_revenue(item.result))
            elif item.name == "overdue_invoices":
                lines.append(_describe_overdue(item.result))
            elif item.name == "anomalies":
                lines.append(_describe_anomalies(item.result))
            elif item.name == "forecast":
                lines.append(_describe_forecast(item.result))
            elif item.name == "customer_summary":
                lines.append(_describe_customer(item.result))
            elif item.name == "churn_risk":
                lines.append(_describe_churn(item.result))
            elif item.name == "decline_recovery":
                lines.append(_describe_decline_recovery(item.result))
        if not lines:
            return (
                "I can read revenue, overdue invoices, anomalies, forecasts, "
                "churn risk, decline recovery and one customer summary."
            )
        return " ".join(lines)


class HttpCopilotProvider:
    """OpenAI-compatible tool calling over httpx, with a hard fallback.

    The tool schemas are sent verbatim; the response may only select a
    whitelisted tool. Any error (network, auth, bad JSON) delegates to the
    deterministic provider so the endpoint never fails because an LLM is down.
    """

    name = "llm"

    def __init__(self, *, base_url: str, api_key: str, model: str, timeout: float) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout
        self._fallback = DeterministicProvider()

    def plan(self, question: str, tools: list[ToolSpec]) -> list[ToolInvocation]:
        try:
            response = httpx.post(
                f"{self._base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={
                    "model": self._model,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "You are a read-only billing analyst. Call tools to "
                                "answer with committed figures. Never guess."
                            ),
                        },
                        {"role": "user", "content": question},
                    ],
                    "tools": [
                        {"type": "function", "function": tool.schema()} for tool in tools
                    ],
                    "tool_choice": "auto",
                },
                timeout=self._timeout,
            )
            response.raise_for_status()
            message = response.json()["choices"][0]["message"]
            invocations: list[ToolInvocation] = []
            for call in message.get("tool_calls") or []:
                function = call.get("function", {})
                name = str(function.get("name", ""))
                if name not in _SPECS:
                    continue
                raw = function.get("arguments") or "{}"
                invocations.append(
                    ToolInvocation(
                        name=name,
                        arguments=json.loads(raw) if isinstance(raw, str) else dict(raw),
                    )
                )
            if invocations:
                return invocations[:MAX_TOOL_CALLS]
        except Exception:
            # Any provider failure (network, auth, bad JSON) must degrade to
            # the deterministic answer, never fail the request.
            logger.warning("copilot_llm_plan_failed", exc_info=True)
        return self._fallback.plan(question, tools)

    def compose(self, question: str, results: list[ToolResult]) -> str:
        return self._fallback.compose(question, results)


def build_provider() -> CopilotProvider:
    settings = get_settings()
    if settings.copilot_base_url and settings.copilot_api_key:
        return HttpCopilotProvider(
            base_url=settings.copilot_base_url,
            api_key=settings.copilot_api_key,
            model=settings.copilot_model,
            timeout=settings.copilot_timeout_seconds,
        )
    return DeterministicProvider()


# -- service -----------------------------------------------------------------


class CopilotService:
    def __init__(self, *, provider: CopilotProvider | None = None) -> None:
        self._provider = provider or build_provider()

    def ask(self, question: str) -> dict[str, Any]:
        with read_only_session() as session:
            invocations = self._provider.plan(question, list(TOOLS))
            results: list[ToolResult] = []
            for invocation in invocations:
                spec = _SPECS.get(invocation.name)
                if spec is None:
                    continue
                try:
                    args = spec.args_model.model_validate(invocation.arguments)
                    payload = spec.handler(session, args)
                except Exception:
                    # One failing tool must not kill the rest of the answer.
                    logger.warning(
                        "copilot_tool_failed", tool=invocation.name, exc_info=True
                    )
                    continue
                results.append(
                    ToolResult(
                        name=invocation.name,
                        arguments=invocation.arguments,
                        result=payload,
                    )
                )
        answer = self._provider.compose(question, results)
        return {
            "answer": answer,
            "provider": self._provider.name,
            "tool_calls": [item.as_dict() for item in results],
        }


# -- deterministic rendering -------------------------------------------------


def _format_amounts(entries: list[dict[str, Any]], empty: str) -> str:
    if not entries:
        return empty
    return ", ".join(
        f"{entry['amount_minor']} {entry['currency']}" for entry in entries
    )


def _describe_revenue(result: dict[str, Any]) -> str:
    return (
        "MRR is "
        + _format_amounts(result.get("mrr_by_currency", []), "zero")
        + "; collected this month "
        + _format_amounts(result.get("collected_this_month_by_currency", []), "nothing")
        + "; refunds this month "
        + _format_amounts(result.get("refunds_this_month_by_currency", []), "nothing")
        + f"; {result.get('overdue_invoices', 0)} overdue invoice(s)."
    )


def _describe_overdue(result: dict[str, Any]) -> str:
    invoices = result.get("invoices", [])
    if not invoices:
        return "No overdue invoices."
    return "Most overdue: " + "; ".join(
        f"{row['number']} {row['remaining_minor']} {row['currency']} "
        f"({row['days_overdue']} days)"
        for row in invoices
    ) + "."


def _describe_anomalies(result: dict[str, Any]) -> str:
    total = result.get("total", 0)
    if not total:
        return "No billing anomalies detected in the last 30 days."
    kinds = ", ".join(f"{kind} x{count}" for kind, count in result["counts"].items())
    return f"{total} anomaly flag(s): {kinds}."


def _describe_forecast(result: dict[str, Any]) -> str:
    horizons = result.get("horizons", [])
    parts: list[str] = [
        f"{horizon['days']}d MRR "
        + _format_amounts(horizon["projected_mrr_by_currency"], "zero")
        for horizon in horizons
    ]
    recovery = horizons[0].get("expected_recovery_by_currency", []) if horizons else []
    return (
        "Forecast: "
        + "; ".join(parts)
        + "; expected dunning recovery "
        + _format_amounts(recovery, "nothing")
        + "."
    )


def _describe_customer(result: dict[str, Any]) -> str:
    customer = result.get("customer", {})
    totals = result.get("totals", {})
    return (
        f"Customer {customer.get('email', 'unknown')}: paid "
        + _format_amounts(totals.get("paid", []), "nothing")
        + ", open balance "
        + _format_amounts(totals.get("open_balance", []), "nothing")
        + "."
    )


def _describe_churn(result: dict[str, Any]) -> str:
    risks = result.get("risks", [])
    if not risks:
        return "No live customer currently carries a churn risk score."
    return "Churn risk: " + "; ".join(
        f"{row['customer_email']} score {row['score']} ({row['tier']}): "
        f"{row['action']}"
        for row in risks
    ) + "."


def _describe_decline_recovery(result: dict[str, Any]) -> str:
    totals = result.get("totals", {})
    declines = int(totals.get("declines", 0))
    if not declines:
        return "No payment declines were recorded in the selected window."
    recovered = int(totals.get("recovered", 0))
    rate = round(float(totals.get("recovery_rate", 0.0)) * 100)
    classes = "; ".join(
        f"{row['decline_class']} {row['recovered']}/{row['declines']}"
        for row in result.get("by_class", [])
        if int(row.get("declines", 0)) > 0
    )
    detail = f" ({classes})" if classes else ""
    return (
        f"Decline recovery over {result.get('window_days')} days: "
        f"{recovered} of {declines} attempts recovered ({rate}%){detail}. "
        "Observational, not causal."
    )


def _first_uuid(value: str) -> uuid.UUID | None:
    for token in value.replace("?", " ").replace(",", " ").split():
        try:
            return uuid.UUID(token)
        except ValueError:
            continue
    return None
