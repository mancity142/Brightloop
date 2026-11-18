"""APScheduler worker: runs the billing cycle on a fixed schedule.

Standalone process (``uv run python -m app.worker``); wired into docker
compose in Phase 11. The same cycle is callable via
``POST /api/v1/admin/billing/run`` for manual/ops triggering.
"""

from __future__ import annotations

import sys

import structlog
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.core.config import get_settings
from app.core.db import dispose_engine, get_session_factory
from app.core.logging import configure_logging
from app.services.billing_engine import run_billing_cycle
from app.services.dunning import run_dunning_ladder
from app.services.email import build_email_sender
from app.services.outbox import drain_outbox
from app.services.retention import purge_expired_reset_tokens, purge_outbox

logger = structlog.get_logger(__name__)

RUN_INTERVAL_MINUTES = 1


def run_once() -> None:
    """Billing + dunning + retention + email delivery in short transactions."""
    session = get_session_factory()()
    try:
        stats = run_billing_cycle(session)
        dunning_stats = run_dunning_ladder(session)
        purged = purge_expired_reset_tokens(session)
        outbox_purged = purge_outbox(session)
        session.commit()
        # Delivery runs only after the business writes are durable
        # (Phase 47); failures are retried by the next cycle.
        email_stats = drain_outbox(session, build_email_sender(get_settings()))
        logger.info(
            "worker_cycle_committed",
            **stats,
            **dunning_stats,
            reset_tokens_purged=purged,
            outbox_rows_purged=outbox_purged,
            **email_stats,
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
