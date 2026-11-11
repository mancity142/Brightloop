"""In-process sliding-window rate limiter.

Sufficient for the single-process dev/test deployments in this phase. When the
app runs with multiple workers/replicas (Phase 11 container deploy) this must
be swapped for a shared store (e.g. Redis); see DECISIONS-007.
"""

from __future__ import annotations

import threading
import time

from app.core.errors import RateLimitError


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: float) -> None:
        """Record a hit for ``key`` or raise :class:`RateLimitError`."""
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._hits.get(key, []) if now - t < window_seconds]
            if len(recent) >= limit:
                retry_after = max(1, int(window_seconds - (now - recent[0])) + 1)
                raise RateLimitError(
                    "Too many attempts. Please try again later.",
                    details={"retry_after_seconds": retry_after},
                )
            recent.append(now)
            self._hits[key] = recent
            # Opportunistic cleanup so the dict cannot grow unboundedly.
            if len(self._hits) > 10_000:
                self._hits = {
                    k: v for k, v in self._hits.items()
                    if v and now - v[-1] < window_seconds
                }

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_limiter: RateLimiter | None = None


def get_rate_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter()
    return _limiter
