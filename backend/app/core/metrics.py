"""In-process metrics registry with a Prometheus text exposition.

No external dependency: counters and histograms are plain dicts guarded by
the GIL's atomic operations (each ``+=`` on an int is atomic enough for
operational signal; exact concurrency accuracy is not the goal - visibility
is). Labels are bounded by design: routes are recorded as path templates
(e.g. ``/api/v1/invoices/{invoice_id}``), never raw request paths, so label
cardinality cannot explode with per-resource traffic.

Exposed series (prefix ``bl_``):
- ``bl_requests_total{method,route,status}`` - cumulative request count
- ``bl_request_duration_seconds_bucket{method,route,le}`` and
  ``_sum``/``_count`` - latency histogram
- ``bl_request_duration_seconds_max{method,route}`` - slowest request seen
  per route since process start (simple signal, no quantile math)
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict

BUCKET_BOUNDS_SECONDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)

_lock = threading.Lock()
_counters: dict[tuple[str, str, str], int] = defaultdict(int)


class _Histogram:
    """One method+route latency histogram (buckets kept in bound order)."""

    def __init__(self) -> None:
        self.buckets: dict[str, int] = {}
        self.total = 0.0
        self.count = 0
        self.max = 0.0

    def add(self, duration_seconds: float) -> None:
        self.total += duration_seconds
        self.count += 1
        self.max = max(self.max, duration_seconds)
        for bound in BUCKET_BOUNDS_SECONDS:
            key = f"{bound}"
            count = self.buckets.get(key, 0)
            if duration_seconds <= bound:
                count += 1
            self.buckets[key] = count  # every bucket always exposed (incl. 0)
        self.buckets["+Inf"] = self.buckets.get("+Inf", 0) + 1


_histograms: dict[tuple[str, str], _Histogram] = defaultdict(_Histogram)


def observe_request(*, method: str, route: str, status: int, duration_seconds: float) -> None:
    """Record one handled request (called by the metrics middleware)."""
    status_bucket = f"{status // 100}xx"
    with _lock:
        _counters[(method, route, str(status))] += 1
        _counters[(method, route, status_bucket)] += 1
        _counters[(method, route, "total")] += 1
        _histograms[(method, route)].add(duration_seconds)


def render_prometheus() -> str:
    """Render the registry in Prometheus text exposition format (0.0.4)."""
    lines: list[str] = []
    with _lock:
        lines.append(
            "# HELP bl_requests_total Total handled requests by method, "
            "route template and status."
        )
        lines.append("# TYPE bl_requests_total counter")
        for (method, route, status), value in sorted(_counters.items()):
            if status == "total":
                continue  # total is derivable; per-status and class suffice
            lines.append(
                f'bl_requests_total{{method="{method}",route="{route}",'
                f'status="{status}"}} {value}'
            )
        lines.append(
            "# HELP bl_request_duration_seconds Request latency histogram."
        )
        lines.append("# TYPE bl_request_duration_seconds histogram")
        for (method, route), hist in sorted(_histograms.items()):
            for le, count in hist.buckets.items():
                lines.append(
                    f'bl_request_duration_seconds_bucket{{method="{method}",'
                    f'route="{route}",le="{le}"}} {count}'
                )
            lines.append(
                f'bl_request_duration_seconds_sum{{method="{method}",'
                f'route="{route}"}} {hist.total:.6f}'
            )
            lines.append(
                f'bl_request_duration_seconds_count{{method="{method}",'
                f'route="{route}"}} {hist.count}'
            )
            lines.append(
                f'bl_request_duration_seconds_max{{method="{method}",'
                f'route="{route}"}} {hist.max:.6f}'
            )
    return "\n".join(lines) + "\n"


# -- Domain counters (Phase 26) ----------------------------------------------
#
# Application-level counters beyond HTTP traffic: payments, refunds, webhook
# outcomes, email delivery. Like bl_requests_total they are per-process and
# reset on restart; the billing worker is a separate process with no HTTP
# listener, so billing-state alerting uses the DB gauges in
# ``render_db_gauges`` instead of in-memory counters (documented honestly in
# docs/OPERATIONS.md).

_counter_docs: dict[str, str] = {
    "bl_payments_total": "Payment outcomes by gateway and result "
    "(applied | failed | replay | recorded).",
    "bl_refunds_total": "Refunds recorded by result (recorded).",
    "bl_webhooks_total": "Gateway webhook outcomes by gateway and result "
    "(applied | failed | replay | rejected).",
    "bl_email_send_total": "Outbound email attempts by result (sent | failed).",
    "bl_alert_webhooks_total": "Alertmanager webhook deliveries by result "
    "(ingested | partial | duplicate | rejected).",
}

_domain_counters: dict[tuple[str, tuple[tuple[str, str], ...]], int] = defaultdict(int)


def increment_counter(name: str, *, doc: str | None = None, **labels: str) -> None:
    """Increment a domain counter (labels sorted for stable rendering).

    ``doc`` registers the HELP text on first use; later calls may omit it.
    """
    if doc is not None:
        _counter_docs.setdefault(name, doc)
    with _lock:
        key = (name, tuple(sorted(labels.items())))
        _domain_counters[key] += 1


def render_domain_counters() -> str:
    lines: list[str] = []
    with _lock:
        rendered_names: set[str] = set()
        for (name, labels), value in sorted(_domain_counters.items()):
            if name not in rendered_names:
                rendered_names.add(name)
                doc = _counter_docs.get(name, f"Domain counter {name}.")
                lines.append(f"# HELP {name} {doc}")
                lines.append(f"# TYPE {name} counter")
            label_str = ",".join(f'{k}="{v}"' for k, v in labels)
            suffix = f"{{{label_str}}}" if label_str else ""
            lines.append(f"{name}{suffix} {value}")
    return "\n".join(lines) + "\n"


def reset_metrics() -> None:
    """Test helper: clear the registry between tests."""
    with _lock:
        _counters.clear()
        _histograms.clear()
        _domain_counters.clear()


def monotonic() -> float:
    """Clock used for durations (exposed for tests/mocking)."""
    return time.perf_counter()
