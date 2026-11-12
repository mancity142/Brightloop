"""Benchmark of hot queries against a seeded database (Phase 9, DECISIONS-020).

Runs each named query through the production service layer several times and
prints the *measured* median wall time - no projections, no estimates. The
database must already be seeded (``python -m app.scripts.seed``); row counts
are printed so the numbers are attributable to a specific data volume.

Usage (from ``backend/``)::

    uv run python -m app.scripts.benchmark --runs 5
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User
from app.services.analytics_service import AnalyticsService
from app.services.billing_engine import InvoiceService

_ADMIN_ACTOR = SimpleNamespace(role="admin", id=uuid.uuid4())


def _bench(
    session: Session,
    label: str,
    fn: Callable[[Session], object],
    runs: int,
) -> dict[str, object]:
    fn(session)  # warm-up (plans caches, pages in OS)
    session.rollback()
    timings: list[float] = []
    for _ in range(runs):
        started = time.perf_counter()
        fn(session)
        elapsed = (time.perf_counter() - started) * 1000
        session.rollback()
        timings.append(elapsed)
    median = statistics.median(timings)
    return {
        "query": label,
        "median_ms": round(median, 2),
        "min_ms": round(min(timings), 2),
        "max_ms": round(max(timings), 2),
        "runs": runs,
    }


def row_counts(session: Session) -> dict[str, int]:
    counts: dict[str, int] = {}
    for label, stmt in (
        ("users", select(func.count()).select_from(User)),
        ("subscriptions", select(func.count()).select_from(Subscription)),
        ("invoices", select(func.count()).select_from(Invoice)),
        ("payments", select(func.count()).select_from(Payment)),
    ):
        counts[label] = int(session.scalar(stmt) or 0)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark hot billing queries.")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--db-url", default=None, help="Override DATABASE_URL")
    args = parser.parse_args(argv)

    settings = get_settings()
    if settings.app_env == "production":
        print("Refusing to run against a production environment.")
        return 2

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session as SASession

    engine = create_engine(args.db_url or str(settings.database_url), future=True)
    with SASession(engine) as session:
        counts = row_counts(session)
        print(f"Database row counts: {counts}")
        if counts["invoices"] < 1_000:
            print(
                "Fewer than 1,000 invoices found - seed first with "
                "`uv run python -m app.scripts.seed`. Numbers below will be "
                "fast but not representative."
            )

        # A random invoice and subscription to exercise point lookups.
        sample_invoice_id = session.scalar(
            select(Invoice.id).order_by(Invoice.issued_at.desc()).limit(1)
        )
        sample_sub_id = session.scalar(
            select(Subscription.id).limit(1)
        )

        def list_all_invoices(s: Session) -> object:
            return InvoiceService(s).list_invoices(
                actor=_ADMIN_ACTOR, customer_id=None, subscription_id=None,
                status=None, limit=50, offset=0,
            )

        def list_customer_invoices(s: Session) -> object:
            customer_id = s.scalar(select(Invoice.customer_id).limit(1))
            return InvoiceService(s).list_invoices(
                actor=_ADMIN_ACTOR, customer_id=customer_id, subscription_id=None,
                status=None, limit=50, offset=0,
            )

        def analytics(s: Session) -> object:
            return AnalyticsService(s).snapshot()

        def overdue_scan(s: Session) -> object:
            return s.scalar(
                select(func.count()).select_from(Invoice).where(
                    Invoice.status == InvoiceStatus.open,
                    Invoice.due_date < datetime.now(UTC),
                )
            )

        def renewal_scan(s: Session) -> object:
            return s.scalar(
                select(func.count()).select_from(Subscription).where(
                    Subscription.status == SubscriptionStatus.active,
                    Subscription.current_period_end <= datetime.now(UTC),
                )
            )

        def payments_for_invoice(s: Session) -> object:
            assert sample_invoice_id is not None
            return s.scalars(
                select(Payment).where(Payment.invoice_id == sample_invoice_id)
            ).all()

        def subscription_invoices(s: Session) -> object:
            assert sample_sub_id is not None
            return s.scalars(
                select(Invoice)
                .where(Invoice.subscription_id == UUID(str(sample_sub_id)))
                .order_by(Invoice.issued_at.desc())
                .limit(50)
            ).all()

        results = [
            _bench(
                session, "invoice list page (limit 50, newest first)",
                list_all_invoices, args.runs,
            ),
            _bench(session, "customer-filtered invoice list", list_customer_invoices, args.runs),
            _bench(session, "analytics snapshot", analytics, args.runs),
            _bench(session, "overdue open-invoice scan (billing)", overdue_scan, args.runs),
            _bench(session, "renewal scan (billing)", renewal_scan, args.runs),
            _bench(session, "payments for one invoice", payments_for_invoice, args.runs),
            _bench(session, "invoices for one subscription", subscription_invoices, args.runs),
        ]

        print(f"\n{'query':<44}{'median ms':>10}{'min ms':>9}{'max ms':>9}")
        for r in results:
            print(
                f"{r['query']!s:<44}"
                f"{r['median_ms']:>10}{r['min_ms']:>9}{r['max_ms']:>9}"
            )
        print(
            "\nEnvironment: local Dockerized Postgres 16; measured wall time, "
            "median of runs after one warm-up run. These are the only "
            "performance numbers the project claims."
        )
    engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
