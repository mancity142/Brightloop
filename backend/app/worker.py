"""APScheduler worker: runs the billing cycle on a fixed schedule.

Standalone process (``uv run python -m app.worker``); wired into docker
compose in Phase 11. The same cycle is callable via
``POST /api/v1/admin/billing/run`` for manual/ops triggering.
"""

from __future__ import annotations

import signal
import sys
import uuid
from collections.abc import Mapping
from typing import Any

import structlog
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.core.clock import Clock, SystemClock, use_clock, utcnow
from app.core.config import get_settings
from app.core.db import dispose_engine, get_session_factory
from app.core.logging import configure_logging
from app.services.alert_paging import (
    deliver_due_alert_pages,
    purge_alert_paging_history,
)
from app.services.audit_context import SOURCE_WORKER, set_audit_context
from app.services.billing_engine import run_billing_cycle
from app.services.churn_evaluation_runs import ChurnEvaluationRunService
from app.services.churn_service import ChurnService
from app.services.dunning import run_dunning_ladder
from app.services.email import build_email_sender
from app.services.idempotency import purge_idempotency_keys
from app.services.outbox import drain_outbox
from app.services.retention import (
    purge_alert_events,
    purge_expired_reset_tokens,
    purge_login_lockouts,
    purge_outbox,
)
from app.services.webhooks import deliver_due, purge_webhook_history

logger = structlog.get_logger(__name__)

RUN_INTERVAL_MINUTES = 1


def _prefixed(prefix: str, values: Mapping[str, object]) -> dict[str, object]:
    """Namespace a stats group so merged log fields cannot collide.

    Billing and dunning both report ``skipped_locked``; the email and outbound
    webhook drains both report ``claimed``/``retried``/``dead``. Passing them
    all as top-level keywords raised ``TypeError`` after the commit, so the
    worker logged a failure every cycle even though the cycle had succeeded.
    """
    return {f"{prefix}_{key}": value for key, value in values.items()}


def run_once(*, clock: Clock | None = None) -> None:
    """Billing + dunning + retention + email delivery in short transactions.

    ``clock`` is injectable so a demo/test can advance business time without
    touching the real wall clock. APScheduler calls this with no arguments.
    """
    session = get_session_factory()()
    correlation_id = f"worker_{uuid.uuid4().hex[:12]}"
    try:
        # Audit context (Phase 59): scheduled mutations record ``worker`` and
        # a per-cycle correlation id, never a stale request's actor.
        set_audit_context(
            session, source=SOURCE_WORKER, correlation_id=correlation_id
        )
        with use_clock(clock or SystemClock()):
            stats = run_billing_cycle(session)
            dunning_stats = run_dunning_ladder(session)
            purged = purge_expired_reset_tokens(session)
            outbox_purged = purge_outbox(session)
            webhook_purged = purge_webhook_history(session)
            idempotency_purged = purge_idempotency_keys(session)
            alert_events_purged = purge_alert_events(session)
            login_lockouts_purged = purge_login_lockouts(session)
            alert_pages_purged = purge_alert_paging_history(session)
            # Daily churn snapshot: the service is a no-op after the first
            # cycle of a UTC day, so calling it every minute stays cheap.
            churn_stats = ChurnService(session).snapshot()
            # Daily churn evaluation (Phase 71): same idea, but it stores an
            # immutable run for review. It never changes the live score.
            evaluation_run = None
            if get_settings().churn_evaluation_daily_enabled:
                evaluation_run = ChurnEvaluationRunService(
                    session
                ).maybe_persist_daily(now=utcnow())
            session.commit()
            # Delivery runs only after the business writes are durable
            # (Phases 47 and 52); failures are retried by the next cycle.
            email_stats = drain_outbox(session, build_email_sender(get_settings()))
            webhook_stats = deliver_due(session)
            alert_paging_stats = deliver_due_alert_pages(session)
            logger.info(
                "worker_cycle_committed",
                correlation_id=correlation_id,
                **_prefixed("billing", stats),
                **_prefixed("dunning", dunning_stats),
                reset_tokens_purged=purged,
                outbox_rows_purged=outbox_purged,
                idempotency_keys_purged=idempotency_purged,
                alert_events_purged=alert_events_purged,
                login_lockouts_purged=login_lockouts_purged,
                alert_pages_purged=alert_pages_purged,
                **_prefixed(
                    "churn",
                    {"written": churn_stats.written, "skipped": churn_stats.skipped},
                ),
                churn_evaluation_run_id=(
                    str(evaluation_run.id)
                    if evaluation_run is not None
                    else None
                ),
                **_prefixed("webhook_purged", webhook_purged),
                **_prefixed("email", email_stats),
                **_prefixed("webhook_delivery", webhook_stats),
                **_prefixed("alert_paging", alert_paging_stats),
            )
    except Exception:
        session.rollback()
        logger.exception("worker_cycle_failed")
        raise
    finally:
        session.close()


def _shutdown_scheduler(scheduler: Any) -> None:
    """Stop the scheduler and wait for an in-flight cycle to finish.

    Docker sends SIGTERM, then waits ``stop_grace_period`` (30s in the
    hardened compose file) before SIGKILL. ``wait=True`` is what makes that
    window useful: a billing/webhook cycle is allowed to commit instead of
    being torn down mid-transaction.
    """
    if getattr(scheduler, "running", False):
        logger.info("worker_shutdown_waiting")
        scheduler.shutdown(wait=True)


def _install_signal_handlers(scheduler: Any) -> None:
    def _handle(signum: int, _frame: object) -> None:
        logger.info("worker_shutdown_requested", signal=signum)
        _shutdown_scheduler(scheduler)

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)


def main() -> int:
    configure_logging()
    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(
        run_once,
        IntervalTrigger(minutes=RUN_INTERVAL_MINUTES),
        id="billing_cycle",
        max_instances=1,
        coalesce=True,
    )
    _install_signal_handlers(scheduler)
    logger.info("worker_started", interval_minutes=RUN_INTERVAL_MINUTES)
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("worker_shutdown_requested", signal="keyboard")
    finally:
        _shutdown_scheduler(scheduler)
        logger.info("worker_stopped")
        dispose_engine()
    return 0


if __name__ == "__main__":
    sys.exit(main())
