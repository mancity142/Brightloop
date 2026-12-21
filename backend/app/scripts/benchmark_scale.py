"""Sprint 3 scale proof: p50/p95 latency for dashboard, invoice list, AR aging.

Runs the production service-layer query paths (the same code the HTTP routes
call) against a seeded scale database and reports actual measured wall times.
Exits non-zero when any p95 reaches the 2,000 ms SLA.

Usage (from ``backend/``)::

    uv run python -m app.scripts.seed_scale --subscriptions 10000
    uv run python -m app.scripts.benchmark_scale --runs 20 --sla-ms 2000
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.models.invoices import Invoice
from app.models.payments import Payment
from app.models.subscriptions import Subscription
from app.models.user import User
from app.services.analytics_service import AnalyticsService
from app.services.billing_engine import InvoiceService

_ADMIN_ACTOR = SimpleNamespace(role="admin", id=uuid.uuid4())


@dataclass(frozen=True)
class BenchmarkResult:
    name: str
    p50_ms: float
    p95_ms: float
    min_ms: float
    max_ms: float
    runs: int

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "p50_ms": round(self.p50_ms, 2),
            "p95_ms": round(self.p95_ms, 2),
            "min_ms": round(self.min_ms, 2),
            "max_ms": round(self.max_ms, 2),
            "runs": self.runs,
        }


def percentile(values: list[float], fraction: float) -> float:
    """Nearest-rank percentile (no interpolation, honest worst-case p95)."""
    if not values:
        raise ValueError("no samples")
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]


def run_benchmark(
    session_factory: sessionmaker[Session],
    *,
    runs: int = 20,
    warmup: int = 2,
) -> list[BenchmarkResult]:
    """Measure each required query; each sample uses a fresh session."""
    queries: list[tuple[str, Callable[[Session], object]]] = [
        ("dashboard (analytics snapshot)", lambda s: AnalyticsService(s).snapshot()),
        (
            "invoice list (limit 50, newest first)",
            lambda s: InvoiceService(s).list_invoices(
                actor=_ADMIN_ACTOR,
                customer_id=None,
                subscription_id=None,
                status=None,
                limit=50,
                offset=0,
            ),
        ),
        ("AR aging report", lambda s: AnalyticsService(s).ar_aging()),
    ]
    results: list[BenchmarkResult] = []
    for name, query in queries:
        for _ in range(warmup):
            with session_factory() as session:
                query(session)
                session.rollback()
        timings: list[float] = []
        for _ in range(runs):
            started = time.perf_counter()
            with session_factory() as session:
                query(session)
                session.rollback()
            timings.append((time.perf_counter() - started) * 1000)
        results.append(
            BenchmarkResult(
                name=name,
                p50_ms=statistics.median(timings),
                p95_ms=percentile(timings, 0.95),
                min_ms=min(timings),
                max_ms=max(timings),
                runs=runs,
            )
        )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify the <2s p95 SLA on a 10k-subscription dataset."
    )
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--sla-ms", type=float, default=2000.0)
    parser.add_argument("--db-url", default=None, help="Override DATABASE_URL")
    parser.add_argument("--min-subscriptions", type=int, default=10_000)
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be >= 1")

    settings = get_settings()
    if settings.app_env == "production":
        print("Refusing to benchmark a production environment.")
        return 2
    db_url = args.db_url or str(settings.database_url)
    engine = create_engine(db_url, future=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    try:
        with factory() as session:
            counts = {
                "users": int(session.scalar(select(func.count()).select_from(User)) or 0),
                "subscriptions": int(
                    session.scalar(select(func.count()).select_from(Subscription)) or 0
                ),
                "invoices": int(session.scalar(select(func.count()).select_from(Invoice)) or 0),
                "payments": int(session.scalar(select(func.count()).select_from(Payment)) or 0),
            }
        print(f"Database row counts: {counts}")
        if counts["subscriptions"] < args.min_subscriptions:
            print(
                f"Need at least {args.min_subscriptions} subscriptions; seed first "
                "with `uv run python -m app.scripts.seed_scale`."
            )
            return 2

        results = run_benchmark(factory, runs=args.runs)
        print(
            f"\n{'query':<40}{'p50 ms':>10}{'p95 ms':>10}"
            f"{'min ms':>10}{'max ms':>10}"
        )
        for result in results:
            print(
                f"{result.name:<40}{result.p50_ms:>10.2f}{result.p95_ms:>10.2f}"
                f"{result.min_ms:>10.2f}{result.max_ms:>10.2f}"
            )
        failures = [r for r in results if r.p95_ms >= args.sla_ms]
        print(
            f"\nSLA: p95 < {args.sla_ms:.0f} ms across {args.runs} runs "
            f"after 2 warm-ups: "
            f"{'PASS' if not failures else 'FAIL'}"
        )
        if failures:
            for result in failures:
                print(
                    f"  FAIL {result.name}: p95 {result.p95_ms:.2f} ms "
                    f">= {args.sla_ms:.0f} ms"
                )
            return 1
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
