"""Tests for the Redis-backed rate limiter (DECISIONS-023).

Uses fakeredis so the sliding-window logic is exercised without a Redis
server; a manual clock makes window expiry deterministic.
"""

from __future__ import annotations

from typing import Any

import fakeredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.errors import RateLimitError
from app.core.rate_limit import RedisRateLimiter


class FakeClock:
    """Injectable wall clock: ``clock()`` returns seconds, advance(seconds)."""

    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture()
def limiter(clock: FakeClock) -> RedisRateLimiter:
    client: Any = fakeredis.FakeStrictRedis(decode_responses=True)
    return RedisRateLimiter(client, clock=clock)


def test_allows_up_to_limit_then_blocks(limiter: RedisRateLimiter) -> None:
    for _ in range(3):
        limiter.check("login:1.2.3.4:a@b.c", limit=3, window_seconds=60)
    with pytest.raises(RateLimitError) as exc:
        limiter.check("login:1.2.3.4:a@b.c", limit=3, window_seconds=60)
    assert exc.value.details is not None
    assert exc.value.details["retry_after_seconds"] >= 1


def test_keys_are_isolated(limiter: RedisRateLimiter) -> None:
    for _ in range(3):
        limiter.check("login:ip1:a@b.c", limit=3, window_seconds=60)
    # A different key starts with a full budget.
    limiter.check("login:ip2:a@b.c", limit=3, window_seconds=60)
    limiter.check("forgot:ip1", limit=3, window_seconds=60)


def test_window_expiry_frees_slots(
    limiter: RedisRateLimiter, clock: FakeClock
) -> None:
    for _ in range(3):
        limiter.check("login:ip:a@b.c", limit=3, window_seconds=60)
    clock.advance(61)
    # All hits expired; the budget is fresh.
    for _ in range(3):
        limiter.check("login:ip:a@b.c", limit=3, window_seconds=60)
    with pytest.raises(RateLimitError):
        limiter.check("login:ip:a@b.c", limit=3, window_seconds=60)


def test_partial_expiry_refills_one_slot(
    limiter: RedisRateLimiter, clock: FakeClock
) -> None:
    limiter.check("login:ip:a@b.c", limit=2, window_seconds=60)
    clock.advance(30)
    limiter.check("login:ip:a@b.c", limit=2, window_seconds=60)
    with pytest.raises(RateLimitError):
        limiter.check("login:ip:a@b.c", limit=2, window_seconds=60)
    clock.advance(31)  # hit at t=0 aged out; hit at t=30 is still in window
    limiter.check("login:ip:a@b.c", limit=2, window_seconds=60)
    with pytest.raises(RateLimitError):
        limiter.check("login:ip:a@b.c", limit=2, window_seconds=60)


def test_reset_clears_all_windows(limiter: RedisRateLimiter) -> None:
    for _ in range(3):
        limiter.check("login:ip:a@b.c", limit=3, window_seconds=60)
    limiter.reset()
    limiter.check("login:ip:a@b.c", limit=3, window_seconds=60)


def test_fails_open_when_redis_unavailable() -> None:
    class BrokenClient:
        def pipeline(self, *args: object, **kwargs: object) -> Any:
            raise RedisConnectionError("redis down")

        def scan_iter(self, *args: object, **kwargs: object) -> Any:
            raise RedisConnectionError("redis down")

    limiter = RedisRateLimiter(BrokenClient())
    # Must not raise even though the store is unreachable.
    limiter.check("login:ip:a@b.c", limit=1, window_seconds=60)


def test_storage_keys_are_hashed_and_prefixed(limiter: RedisRateLimiter) -> None:
    limiter.check("login:ip:a@b.c", limit=1, window_seconds=60)
    client = limiter._client
    keys = list(client.scan_iter("bl:rl:*"))
    assert len(keys) == 1
    assert "a@b.c" not in keys[0]  # no PII in Redis keys
