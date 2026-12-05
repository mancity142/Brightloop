"""Health and readiness endpoints (used by Docker, CI and load balancers)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.api.deps import get_metrics_actor
from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.db import get_db
from app.core.metrics import render_domain_counters, render_prometheus
from app.core.version import APP_VERSION
from app.models.churn_evaluation import ChurnEvaluationRun, ChurnPromotionReview
from app.models.invoices import Invoice, InvoiceStatus
from app.models.outbox import OutboxEmail, OutboxStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.webhooks import WebhookDelivery, WebhookDeliveryStatus
from app.services.anomaly_service import AnomalyService
from app.services.churn_service import ChurnService
from app.services.forecast_service import ForecastService
from app.services.ledger_invariants import check_ledger_invariants
from app.services.recovery import RecoveryService

router = APIRouter(tags=["health"])

# DB gauges are queried at scrape time. Prometheus scrapes every 15s; a
# 15s per-process cache keeps a single scrape from issuing a dozen aggregate
# queries while still reflecting billing changes on the next scrape.
_DB_GAUGE_TTL_SECONDS = 15.0
_db_gauge_cache: tuple[float, str] | None = None
_db_gauge_lock = threading.Lock()

# Metrics written by infra/backup/*.sh into the shared `backupstatus` volume.
# Only these names are accepted from the mounted files; anything else is
# ignored so a corrupted status file cannot inject arbitrary exposition.
_BACKUP_METRICS: dict[str, str] = {
    "billing_backup_last_verified_timestamp_seconds": (
        "Unix time of the last local dump whose sha256 manifest was verified."
    ),
    "billing_backup_last_offsite_verified_timestamp_seconds": (
        "Unix time of the last filesystem off-site copy verified at the destination."
    ),
    "billing_backup_last_s3_verified_timestamp_seconds": (
        "Unix time of the last encrypted S3 copy verified by download/decrypt round trip."
    ),
}


def reset_db_gauge_cache() -> None:
    """Test helper: drop the cached DB exposition between tests."""
    global _db_gauge_cache
    with _db_gauge_lock:
        _db_gauge_cache = None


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
    # Billing Intelligence is computed separately: a defect in one service
    # must never hide the core billing-state gauges above.
    anomaly_report: dict[str, Any] | None = None
    forecast_report: dict[str, Any] | None = None
    try:
        anomaly_report = AnomalyService(session, now=now).detect()
        forecast_report = ForecastService(session, now=now).forecast()
    except Exception:
        import structlog

        structlog.get_logger(__name__).warning(
            "metrics_intelligence_gauges_unavailable"
        )
    # Churn risk is a third, independently failing query. It reads the last
    # persisted snapshot rather than rescoring every customer at scrape time.
    churn_counts: dict[str, int] | None = None
    try:
        churn_counts = ChurnService(session, now=now).latest_tier_counts()
    except Exception:
        import structlog

        structlog.get_logger(__name__).warning(
            "metrics_churn_gauges_unavailable"
        )
    # Churn evaluation (Phase 71): the latest stored run and how many runs are
    # waiting for a decision. An empty table is reported as no series, not as
    # zero, so "never evaluated" is distinguishable from "evaluated, no drift".
    evaluation_run: ChurnEvaluationRun | None = None
    evaluation_runs_total = 0
    evaluation_pending_reviews = 0
    try:
        evaluation_run = session.scalars(
            select(ChurnEvaluationRun)
            .order_by(
                ChurnEvaluationRun.as_of.desc(),
                ChurnEvaluationRun.created_at.desc(),
            )
            .limit(1)
        ).one_or_none()
        evaluation_runs_total = (
            session.scalar(
                select(func.count()).select_from(ChurnEvaluationRun)
            )
            or 0
        )
        evaluation_pending_reviews = (
            session.scalar(
                select(func.count())
                .select_from(ChurnEvaluationRun)
                .outerjoin(
                    ChurnPromotionReview,
                    ChurnPromotionReview.run_id == ChurnEvaluationRun.id,
                )
                .where(ChurnPromotionReview.id.is_(None))
            )
            or 0
        )
    except Exception:
        import structlog

        structlog.get_logger(__name__).warning(
            "metrics_churn_evaluation_gauges_unavailable"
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
    # Phase 60 aliases: the `billing_*` names are the ones the paging rules
    # use. The `bl_*` series above are kept so existing dashboards and
    # operator queries keep working unchanged.
    lines.extend(
        [
            "# HELP billing_outbox_oldest_pending_age_seconds Age of the "
            "oldest deliverable email (0 when none is due).",
            "# TYPE billing_outbox_oldest_pending_age_seconds gauge",
            f"billing_outbox_oldest_pending_age_seconds {outbox_age:.1f}",
            "# HELP billing_webhook_dead_letter_total Webhook deliveries that "
            "exhausted retries.",
            "# TYPE billing_webhook_dead_letter_total gauge",
            f"billing_webhook_dead_letter_total {webhook_dead}",
            "# HELP billing_ledger_invariant_violations_total Sum of all ledger "
            "invariant violations (must be 0; page on > 0).",
            "# TYPE billing_ledger_invariant_violations_total gauge",
            f"billing_ledger_invariant_violations_total {ledger['total']}",
        ]
    )
    # Billing Intelligence (Phase 62): anomaly counts by kind and the forecast
    # MRR/recovery by horizon and currency. A zero series is emitted for every
    # known anomaly kind so an alert can reference it before the first flag.
    if anomaly_report is not None:
        counts = anomaly_report["counts"]
        lines.extend(
            [
                "# HELP bl_db_billing_anomalies Detected billing anomalies in "
                "the lookback window, by kind.",
                "# TYPE bl_db_billing_anomalies gauge",
            ]
        )
        for kind in (
            "invoice_spike",
            "duplicate_charge",
            "refund_velocity",
            "refund_ratio",
        ):
            lines.append(
                f'bl_db_billing_anomalies{{kind="{kind}"}} {counts.get(kind, 0)}'
            )
        lines.extend(
            [
                "# HELP bl_db_billing_anomalies_total Total detected billing "
                "anomalies in the lookback window.",
                "# TYPE bl_db_billing_anomalies_total gauge",
                f"bl_db_billing_anomalies_total {anomaly_report['total']}",
            ]
        )
    if forecast_report is not None:
        lines.extend(
            [
                "# HELP bl_db_forecast_mrr_minor Projected MRR by horizon and "
                "currency (integer minor units).",
                "# TYPE bl_db_forecast_mrr_minor gauge",
            ]
        )
        for horizon in forecast_report["horizons"]:
            for amount in horizon["projected_mrr_by_currency"]:
                lines.append(
                    f'bl_db_forecast_mrr_minor{{horizon="{horizon["days"]}d",'
                    f'currency="{amount["currency"]}"}} {amount["amount_minor"]}'
                )
        lines.extend(
            [
                "# HELP bl_db_forecast_recovery_minor Expected dunning recovery "
                "by horizon and currency (integer minor units).",
                "# TYPE bl_db_forecast_recovery_minor gauge",
            ]
        )
        for horizon in forecast_report["horizons"]:
            recovery_by_currency = {
                amount["currency"]: amount["amount_minor"]
                for amount in horizon["expected_recovery_by_currency"]
            }
            # Emit a zero series for every projected currency: an alert can
            # reference the gauge even before the first recovery is recorded.
            for amount in horizon["projected_mrr_by_currency"]:
                currency = amount["currency"]
                lines.append(
                    f'bl_db_forecast_recovery_minor{{horizon="{horizon["days"]}d",'
                    f'currency="{currency}"}} '
                    f'{recovery_by_currency.get(currency, 0)}'
                )
    if churn_counts is not None:
        lines.extend(
            [
                "# HELP bl_db_churn_risk_customers Customers in the latest churn "
                "risk snapshot, by tier.",
                "# TYPE bl_db_churn_risk_customers gauge",
            ]
        )
        # Emit every tier, including zeros, so an alert can reference a tier
        # before the first customer lands in it.
        for tier in ("low", "watch", "at_risk", "critical"):
            lines.append(
                f'bl_db_churn_risk_customers{{tier="{tier}"}} '
                f'{churn_counts.get(tier, 0)}'
            )
    if evaluation_run is not None:
        coverage = evaluation_run.coverage or {}
        drift = evaluation_run.drift or {}
        raw_day_ratio = coverage.get("coverage_ratio", 0.0)
        day_ratio = (
            float(raw_day_ratio)
            if isinstance(raw_day_ratio, (int, float))
            else 0.0
        )
        raw_customer_ratio = coverage.get("customer_coverage_ratio", 0.0)
        customer_ratio = (
            float(raw_customer_ratio)
            if isinstance(raw_customer_ratio, (int, float))
            else 0.0
        )
        age = max(0.0, (now - evaluation_run.as_of).total_seconds())
        lines.extend(
            [
                "# HELP bl_db_churn_eval_runs_total Stored churn evaluation "
                "runs.",
                "# TYPE bl_db_churn_eval_runs_total gauge",
                f"bl_db_churn_eval_runs_total {evaluation_runs_total}",
                "# HELP bl_db_churn_eval_pending_reviews Stored runs with no "
                "promotion decision yet.",
                "# TYPE bl_db_churn_eval_pending_reviews gauge",
                f"bl_db_churn_eval_pending_reviews {evaluation_pending_reviews}",
                "# HELP bl_db_churn_eval_latest_run_timestamp_seconds Unix "
                "time of the latest stored run's business time.",
                "# TYPE bl_db_churn_eval_latest_run_timestamp_seconds gauge",
                "bl_db_churn_eval_latest_run_timestamp_seconds "
                f"{evaluation_run.as_of.timestamp():.0f}",
                "# HELP bl_db_churn_eval_latest_age_seconds Age of the latest "
                "stored run.",
                "# TYPE bl_db_churn_eval_latest_age_seconds gauge",
                f"bl_db_churn_eval_latest_age_seconds {age:.1f}",
                "# HELP bl_db_churn_eval_coverage_ratio Share of days in the "
                "latest run's window with any snapshot.",
                "# TYPE bl_db_churn_eval_coverage_ratio gauge",
                "bl_db_churn_eval_coverage_ratio "
                f"{day_ratio:.4f}",
                "# HELP bl_db_churn_eval_customer_coverage_ratio Share of "
                "expected customer-days with a snapshot.",
                "# TYPE bl_db_churn_eval_customer_coverage_ratio gauge",
                "bl_db_churn_eval_customer_coverage_ratio "
                f"{customer_ratio:.4f}",
                "# HELP bl_db_churn_eval_drift_detected 1 when the latest run "
                "flagged train/test drift.",
                "# TYPE bl_db_churn_eval_drift_detected gauge",
                "bl_db_churn_eval_drift_detected "
                f"{1 if drift.get('drift_detected') else 0}",
                "# HELP bl_db_churn_eval_promotion_recommended 1 when the "
                "latest run recommends promotion.",
                "# TYPE bl_db_churn_eval_promotion_recommended gauge",
                "bl_db_churn_eval_promotion_recommended "
                f"{1 if evaluation_run.promotion_recommended else 0}",
                "# HELP bl_db_churn_eval_insufficient 1 when the latest run "
                "was withheld for insufficient data.",
                "# TYPE bl_db_churn_eval_insufficient gauge",
                "bl_db_churn_eval_insufficient "
                f"{1 if evaluation_run.insufficient_data else 0}",
            ]
        )
    # Decline recovery is another independently failing query (Phase 65). The
    # 30-day window matches the default report; it is a trend gauge, not a
    # ledger figure.
    recovery_rates: dict[str, float] | None = None
    try:
        report = RecoveryService(session, now=now).report(
            window_days=30, recovery_window_days=30
        )
        recovery_rates = {
            row.decline_class: row.stats.recovery_rate for row in report.by_class
        }
    except Exception:
        import structlog

        structlog.get_logger(__name__).warning(
            "metrics_decline_recovery_unavailable"
        )
    if recovery_rates is not None:
        lines.extend(
            [
                "# HELP bl_decline_recovery_rate Share of decline events followed "
                "by a succeeded payment within 30 days, by class.",
                "# TYPE bl_decline_recovery_rate gauge",
            ]
        )
        for decline_class in ("soft", "hard", "no_retry", "unknown"):
            lines.append(
                f'bl_decline_recovery_rate{{window="30d",'
                f'decline_class="{decline_class}"}} '
                f'{recovery_rates.get(decline_class, 0.0)}'
            )
    return "\n".join(lines)


def _render_db_gauges_cached(session: Session) -> str:
    """Return the DB exposition, refreshing it at most once per TTL.

    A failed query is not cached: the next scrape retries immediately (the
    readiness probe is the independent signal for a DB outage).
    """
    global _db_gauge_cache
    now = time.monotonic()
    with _db_gauge_lock:
        cached = _db_gauge_cache
    if cached is not None and now - cached[0] < _DB_GAUGE_TTL_SECONDS:
        return cached[1]
    rendered = _render_db_gauges(session)
    if rendered:
        with _db_gauge_lock:
            _db_gauge_cache = (time.monotonic(), rendered)
    return rendered


def _render_backup_gauges(directory: str | Path | None = None) -> str:
    """Read verified-backup timestamps written by the backup container.

    The backup service writes one small ``*.prom`` file per rail (local,
    filesystem off-site, encrypted S3). The backend mounts that volume
    read-only and republishes the timestamps here, so Prometheus can alert on
    backup freshness without scraping the backup container. Missing files
    simply produce no series; a deployment that never enables backups will
    be caught by the `absent_over_time` rule, not by a fabricated zero.
    """
    root = Path(directory) if directory is not None else Path(
        get_settings().backup_status_dir
    )
    values: dict[str, str] = {}
    try:
        files = sorted(root.glob("*.prom"))
    except OSError:
        return ""
    for path in files:
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for raw in content.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            name, _, value = line.partition(" ")
            if name not in _BACKUP_METRICS:
                continue
            try:
                float(value)
            except ValueError:
                continue
            values[name] = value
    if not values:
        return ""
    lines: list[str] = []
    for name in sorted(values):
        lines.append(f"# HELP {name} {_BACKUP_METRICS[name]}")
        lines.append(f"# TYPE {name} gauge")
        lines.append(f"{name} {values[name]}")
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
    db_gauges = _render_db_gauges_cached(session)
    if db_gauges:
        body += "\n" + db_gauges + "\n"
    backup_gauges = _render_backup_gauges()
    if backup_gauges:
        body += "\n" + backup_gauges + "\n"
    return Response(
        content=body,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
