"""APScheduler worker: runs the billing cycle on a fixed schedule.

Standalone process (``uv run python -m app.worker``); wired into docker
compose in Phase 11. The same cycle is callable via
``POST /api/v1/admin/billing/run`` for manual/ops triggering.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Mapping

import structlog
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.core.clock import Clock, SystemClock, use_clock
from app.core.config import get_settings
from app.core.db import dispose_engine, get_session_factory
from app.core.logging import configure_logging
from app.services.audit_context import SOURCE_WORKER, set_audit_context
from app.services.billing_engine import run_billing_cycle
from app.services.dunning import run_dunning_ladder
from app.services.email import build_email_sender
from app.services.idempotency import purge_idempotency_keys
from app.services.outbox import drain_outbox
from app.services.retention import purge_expired_reset_tokens, purge_outbox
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
            session.commit()
            # Delivery runs only after the business writes are durable
            # (Phases 47 and 52); failures are retried by the next cycle.
            email_stats = drain_outbox(session, build_email_sender(get_settings()))
            webhook_stats = deliver_due(session)
            logger.info(
                "worker_cycle_committed",
                correlation_id=correlation_id,
                **_prefixed("billing", stats),
                **_prefixed("dunning", dunning_stats),
                reset_tokens_purged=purged,
                outbox_rows_purged=outbox_purged,
                idempotency_keys_purged=idempotency_purged,
                **_prefixed("webhook_purged", webhook_purged),
                **_prefixed("email", email_stats),
                **_prefixed("webhook_delivery", webhook_stats),
            )
    except Exception:
        session.rollback()
        logger.exception("worker_cycle_failed")
        raise
    finally:
        session.close()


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
    logger.info("worker_started", interval_minutes=RUN_INTERVAL_MINUTES)
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("worker_stopped")
    finally:
        dispose_engine()
    return 0


if __name__ == "__main__":
    sys.exit(main())
