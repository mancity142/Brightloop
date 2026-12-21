"""Rate limiting: in-process sliding window or shared Redis sliding window.

The in-process limiter is the default for single-process dev/test runs. When
``REDIS_URL`` is set, ``RedisRateLimiter`` keeps the sliding window in a Redis
sorted set so the limit is shared across processes, replicas and restarts
(DECISIONS-023). If Redis is unreachable, checks fail *open* (request
allowed) with a loud warning: the limiter protects against brute force, and
a store outage should not take authentication down with it. See
DECISIONS-023 for the trade-off discussion.
"""

from __future__ import annotations

import hashlib
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

import structlog

from app.core.errors import RateLimitError

logger = structlog.get_logger(__name__)

_KEY_PREFIX = "bl:rl:"


class RateLimiter:
    """In-process sliding-window limiter (single process only)."""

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

    # -- account lockout (Sprint 3) ---------------------------------------
    def is_locked(self, key: str, limit: int, window_seconds: float) -> bool:
        """True when ``key`` has reached ``limit`` failures in the window."""
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._hits.get(key, []) if now - t < window_seconds]
            if recent:
                self._hits[key] = recent
            else:
                self._hits.pop(key, None)
            return len(recent) >= limit

    def record_failure(self, key: str, window_seconds: float) -> None:
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._hits.get(key, []) if now - t < window_seconds]
            recent.append(now)
            self._hits[key] = recent

    def clear(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)


class RedisRateLimiter:
    """Shared sliding-window limiter backed by a Redis sorted set.

    Each call prunes entries older than the window, counts the rest, and only
    records the hit when under the limit (so rejected attempts do not extend
    the window). The check and the write are two round-trips; the tiny
    over-admit race under concurrency is accepted and documented in
    DECISIONS-023 - it biases the limiter permissive, never the other way.

    ``clock`` is injectable for tests.
    """

    def __init__(self, client: Any, clock: Callable[[], float] = time.time) -> None:
        self._client = client
        self._clock = clock

    @staticmethod
    def _storage_key(key: str) -> str:
        # Keys may contain emails/IPs; hash so Redis keys are bounded and safe.
        digest = hashlib.sha256(key.encode()).hexdigest()
        return f"{_KEY_PREFIX}{digest}"

    def check(self, key: str, limit: int, window_seconds: float) -> None:
        storage_key = self._storage_key(key)
        now = self._clock()
        try:
            with self._client.pipeline() as pipe:
                pipe.zremrangebyscore(storage_key, 0, now - window_seconds)
                pipe.zcard(storage_key)
                count = int(pipe.execute()[1])
            if count >= limit:
                retry_after = self._retry_after(storage_key, now, window_seconds)
                raise RateLimitError(
                    "Too many attempts. Please try again later.",
                    details={"retry_after_seconds": retry_after},
                )
            member = f"{now:.6f}-{uuid.uuid4().hex}"
            with self._client.pipeline() as pipe:
                pipe.zadd(storage_key, {member: now})
                pipe.pexpire(storage_key, int(window_seconds * 1000) + 1_000)
                pipe.execute()
        except RateLimitError:
            raise
        except Exception:
            # Fail open: availability over strictness (DECISIONS-023).
            logger.exception("rate_limiter_unavailable", backend="redis")
            return

    def _retry_after(
        self, storage_key: str, now: float, window_seconds: float
    ) -> int:
        try:
            oldest = self._client.zrange(storage_key, 0, 0, withscores=True)
            if oldest:
                retry = oldest[0][1] + window_seconds - now
                return max(1, int(retry) + 1)
        except Exception:
            pass
        return max(1, int(window_seconds) + 1)

    def reset(self) -> None:
        try:
            keys = list(self._client.scan_iter(f"{_KEY_PREFIX}*"))
            if keys:
                self._client.delete(*keys)
        except Exception:
            logger.exception("rate_limiter_reset_failed", backend="redis")

    # -- account lockout (Sprint 3) ---------------------------------------
    def is_locked(self, key: str, limit: int, window_seconds: float) -> bool:
        storage_key = self._storage_key(key)
        now = self._clock()
        try:
            with self._client.pipeline() as pipe:
                pipe.zremrangebyscore(storage_key, 0, now - window_seconds)
                pipe.zcard(storage_key)
                return int(pipe.execute()[1]) >= limit
        except Exception:
            logger.exception("rate_limiter_unavailable", backend="redis")
            return False  # fail open, like check()

    def record_failure(self, key: str, window_seconds: float) -> None:
        storage_key = self._storage_key(key)
        now = self._clock()
        try:
            member = f"{now:.6f}-{uuid.uuid4().hex}"
            with self._client.pipeline() as pipe:
                pipe.zadd(storage_key, {member: now})
                pipe.pexpire(storage_key, int(window_seconds * 1000) + 1_000)
                pipe.execute()
        except Exception:
            logger.exception("rate_limiter_unavailable", backend="redis")

    def clear(self, key: str) -> None:
        try:
            self._client.delete(self._storage_key(key))
        except Exception:
            logger.exception("rate_limiter_unavailable", backend="redis")


_limiter: RateLimiter | RedisRateLimiter | None = None


def get_rate_limiter() -> RateLimiter | RedisRateLimiter:
    global _limiter
    if _limiter is None:
        from app.core.config import get_settings

        redis_url = get_settings().redis_url
        if redis_url:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(redis_url, decode_responses=True)
            _limiter = RedisRateLimiter(client)
        else:
            _limiter = RateLimiter()
    return _limiter


def set_rate_limiter(limiter: RateLimiter | RedisRateLimiter | None) -> None:
    """Override the global limiter (tests); ``None`` restores lazy creation."""
    global _limiter
    _limiter = limiter
