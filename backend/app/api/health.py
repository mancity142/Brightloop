"""Health and readiness endpoints (used by Docker, CI and load balancers)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.api.deps import get_metrics_actor
from app.core.clock import utcnow
from app.core.db import get_db
from app.core.metrics import render_domain_counters, render_prometheus
from app.core.version import APP_VERSION
from app.models.invoices import Invoice, InvoiceStatus
from app.models.outbox import OutboxEmail, OutboxStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.webhooks import WebhookDelivery, WebhookDeliveryStatus
from app.services.ledger_invariants import check_ledger_invariants

router = APIRouter(tags=["health"])


@router.get("/health", summary="Liveness probe")
def health() -> dict:
    return {"status": "ok", "version": APP_VERSION}


@router.get("/ready", summary="Readiness probe (checks DB connectivity)")
def ready(db: Session = Depends(get_db)) -> dict:
    db.execute(text("SELECT 1"))
    return {"status": "ready", "version": APP_VERSION}


def _render_db_gauges(session: Session) -> str:
    """DB-derived revenue gauges appended to the metrics exposition.

    The billing worker is a separate process with no HTTP listener, so its
    in-memory counters would be invisible to Prometheus. These gauges are
    computed from the database at scrape time instead - they are the honest
    signal for billing-state alerts (past-due backlog etc.). On a DB problem
    they are simply omitted (the readiness probe goes red independently).
    """
    now = utcnow()
    try:
        open_invoices = session.scalar(
            select(func.count())
            .select_from(Invoice)
            .where(Invoice.status == InvoiceStatus.open)
        )
        past_due_invoices = session.scalar(
            select(func.count())
            .select_from(Invoice)
            .where(
                Invoice.status == InvoiceStatus.open,
                Invoice.due_date.isnot(None),
                Invoice.due_date < now,
            )
        )
        past_due_subscriptions = session.scalar(
            select(func.count())
            .select_from(Subscription)
            .where(Subscription.status == SubscriptionStatus.past_due)
        )
        outbox_active = (OutboxStatus.pending, OutboxStatus.sending)
        outbox_pending = session.scalar(
            select(func.count())
            .select_from(OutboxEmail)
            .where(OutboxEmail.status.in_(outbox_active))
        )
        outbox_dead = session.scalar(
            select(func.count())
            .select_from(OutboxEmail)
            .where(OutboxEmail.status == OutboxStatus.dead)
        )
        outbox_overdue = session.scalar(
            select(func.count())
            .select_from(OutboxEmail)
            .where(
                OutboxEmail.status.in_(outbox_active),
                OutboxEmail.available_at <= now,
            )
        )
        outbox_oldest_due = session.scalar(
            select(func.min(OutboxEmail.available_at)).where(
                OutboxEmail.status.in_(outbox_active),
                OutboxEmail.available_at <= now,
            )
        )
        delivery_active = (
            WebhookDeliveryStatus.pending,
            WebhookDeliveryStatus.sending,
        )
        webhook_pending = session.scalar(
            select(func.count())
            .select_from(WebhookDelivery)
            .where(WebhookDelivery.status.in_(delivery_active))
        )
        webhook_dead = session.scalar(
            select(func.count())
            .select_from(WebhookDelivery)
            .where(WebhookDelivery.status == WebhookDeliveryStatus.dead)
        )
        webhook_overdue = session.scalar(
            select(func.count())
            .select_from(WebhookDelivery)
            .where(
                WebhookDelivery.status.in_(delivery_active),
                WebhookDelivery.available_at <= now,
            )
        )
        webhook_oldest_due = session.scalar(
            select(func.min(WebhookDelivery.available_at)).where(
                WebhookDelivery.status.in_(delivery_active),
                WebhookDelivery.available_at <= now,
            )
        )
        ledger = check_ledger_invariants(session)
    except Exception:
        import structlog

        structlog.get_logger(__name__).warning("metrics_db_gauges_unavailable")
        return ""
    outbox_age = (
        max(0.0, (now - outbox_oldest_due).total_seconds())
        if outbox_oldest_due is not None
        else 0.0
    )
    webhook_age = (
        max(0.0, (now - webhook_oldest_due).total_seconds())
        if webhook_oldest_due is not None
        else 0.0
    )
    lines = [
        "# HELP bl_db_invoices_open Open invoices in the database.",
        "# TYPE bl_db_invoices_open gauge",
        f"bl_db_invoices_open {open_invoices}",
        "# HELP bl_db_invoices_past_due Open invoices past their due date.",
        "# TYPE bl_db_invoices_past_due gauge",
        f"bl_db_invoices_past_due {past_due_invoices}",
        "# HELP bl_db_subscriptions_past_due Subscriptions in past_due state.",
        "# TYPE bl_db_subscriptions_past_due gauge",
        f"bl_db_subscriptions_past_due {past_due_subscriptions}",
        "# HELP bl_db_outbox_pending Queued/claimed emails not yet terminal.",
        "# TYPE bl_db_outbox_pending gauge",
        f"bl_db_outbox_pending {outbox_pending}",
        "# HELP bl_db_outbox_overdue Deliverable emails whose available_at has "
        "passed (a stuck sender).",
        "# TYPE bl_db_outbox_overdue gauge",
        f"bl_db_outbox_overdue {outbox_overdue}",
        "# HELP bl_db_outbox_oldest_due_age_seconds Age of the oldest "
        "deliverable email (0 when none is due).",
        "# TYPE bl_db_outbox_oldest_due_age_seconds gauge",
        f"bl_db_outbox_oldest_due_age_seconds {outbox_age:.1f}",
        "# HELP bl_db_outbox_dead Emails that exhausted retries.",
        "# TYPE bl_db_outbox_dead gauge",
        f"bl_db_outbox_dead {outbox_dead}",
        "# HELP bl_db_webhook_deliveries_pending Queued/claimed webhook "
        "deliveries not yet terminal.",
        "# TYPE bl_db_webhook_deliveries_pending gauge",
        f"bl_db_webhook_deliveries_pending {webhook_pending}",
        "# HELP bl_db_webhook_deliveries_overdue Deliverable webhook "
        "deliveries whose available_at has passed.",
        "# TYPE bl_db_webhook_deliveries_overdue gauge",
        f"bl_db_webhook_deliveries_overdue {webhook_overdue}",
        "# HELP bl_db_webhook_oldest_due_age_seconds Age of the oldest "
        "deliverable webhook (0 when none is due).",
        "# TYPE bl_db_webhook_oldest_due_age_seconds gauge",
        f"bl_db_webhook_oldest_due_age_seconds {webhook_age:.1f}",
        "# HELP bl_db_webhook_dead_letters Webhook deliveries that exhausted "
        "retries (replayable, but require an operator).",
        "# TYPE bl_db_webhook_dead_letters gauge",
        f"bl_db_webhook_dead_letters {webhook_dead}",
        "# HELP bl_ledger_invariant_violations_total Sum of all ledger "
        "invariant violations (must be 0; page on > 0).",
        "# TYPE bl_ledger_invariant_violations_total gauge",
        f"bl_ledger_invariant_violations_total {ledger['total']}",
    ]
    lines.append(
        "# HELP bl_ledger_invariant_violations Violations by invariant name."
    )
    lines.append("# TYPE bl_ledger_invariant_violations gauge")
    for name, value in ledger.items():
        if name == "total":
            continue
        lines.append(f'bl_ledger_invariant_violations{{invariant="{name}"}} {value}')
    return "\n".join(lines)


@router.get(
    "/metrics",
    summary="Prometheus metrics (staff/admin; scrape with an authenticated job)",
    response_class=Response,
)
def metrics(
    _actor: object = Depends(get_metrics_actor),
    session: Session = Depends(get_db),
) -> Response:
    body = render_prometheus() + render_domain_counters()
    db_gauges = _render_db_gauges(session)
    if db_gauges:
        body += "\n" + db_gauges + "\n"
    return Response(
        content=body,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
