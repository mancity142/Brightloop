"""Load-test harness for Brightloop (Phase 41).

Honest scope: a steady-state read profile against a running stack -
the liveness probe, the catalog listing, and the admin dashboard
analytics endpoint, all through the TLS edge (the path real users
take). Write endpoints are deliberately excluded: a load test must not
manufacture invoices, subscriptions, or dunning events in the database
it is testing.

The auth rate limiter only guards login/register/forgot/reset, so one
login per run is safe and the reads are unlimited.

Usage (from the backend venv, which has httpx):
  cd backend
  uv run python ../infra/loadtest/loadtest.py \
      --base-url https://localhost \
      --email ops@example.com --password 'Str0ng!Pr0d-Pass' \
      --concurrency 20 --seconds 60

Results are measured wall-clock numbers (requests, RPS, latency
percentiles, errors) - nothing is simulated or extrapolated.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import ssl
import time

import httpx


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    index = min(len(sorted_values) - 1, int(round((pct / 100) * len(sorted_values))))
    return sorted_values[index]


async def worker(
    client: httpx.AsyncClient,
    session_cookie: str,
    stop_at: float,
    latencies: list[float],
    statuses: dict[int, int],
    lock: asyncio.Lock,
) -> None:
    paths = ["/api/v1/health", "/api/v1/products?limit=50", "/api/v1/admin/analytics"]
    while time.monotonic() < stop_at:
        for path in paths:
            start = time.perf_counter()
            try:
                resp = await client.get(
                    path,
                    cookies={"bl_session": session_cookie},
                )
                status = resp.status_code
            except Exception:
                status = 0  # transport error (timeout, TLS, connection)
            elapsed_ms = (time.perf_counter() - start) * 1000
            async with lock:
                latencies.append(elapsed_ms)
                statuses[status] = statuses.get(status, 0) + 1


async def run(args: argparse.Namespace) -> None:
    # Self-signed staging certs are expected here; real deployments test
    # through their CA-issued cert and can drop this.
    tls = ssl.create_default_context()
    tls.check_hostname = False
    tls.verify_mode = ssl.CERT_NONE

    async with httpx.AsyncClient(
        base_url=args.base_url, verify=tls, timeout=10.0
    ) as client:
        login = await client.post(
            "/api/v1/auth/login",
            json={"email": args.email, "password": args.password},
        )
        if login.status_code != 200:
            raise SystemExit(f"login failed: {login.status_code} {login.text[:200]}")
        session_cookie = login.cookies.get("bl_session", "")
        print(f"[loadtest] logged in; profile: {args.concurrency} workers, {args.seconds}s")
        print(f"[loadtest] targets: health, products list, admin analytics")

        latencies: list[float] = []
        statuses: dict[int, int] = {}
        lock = asyncio.Lock()
        stop_at = time.monotonic() + args.seconds
        started = time.monotonic()

        await asyncio.gather(
            *(
                worker(client, session_cookie, stop_at, latencies, statuses, lock)
                for _ in range(args.concurrency)
            )
        )

        wall = time.monotonic() - started
        ordered = sorted(latencies)
        total = len(ordered)
        print("\n=== measured results ===")
        print(f"requests completed : {total}")
        print(f"wall time          : {wall:.1f}s")
        print(f"throughput         : {total / wall:.1f} req/s")
        if ordered:
            print(f"latency p50 / p95 / p99 / max (ms): "
                  f"{percentile(ordered, 50):.0f} / {percentile(ordered, 95):.0f} / "
                  f"{percentile(ordered, 99):.0f} / {ordered[-1]:.0f}")
        print("status counts      :", dict(sorted(statuses.items())))
        failures = statuses.get(0, 0) + sum(
            c for s, c in statuses.items() if s >= 500
        )
        print(f"errors (transport+5xx): {failures}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="https://localhost")
    parser.add_argument("--email", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--seconds", type=int, default=60)
    asyncio.run(run(parser.parse_args()))
