"""Injectable time source (Phase 56).

Business timestamps must be controllable in tests and demo scripts without
patching ``datetime`` globally. Services call :func:`utcnow` instead of
``datetime.now(UTC)``; the active clock is resolved in this order:

1. a per-request/per-cycle :class:`Clock` bound with :func:`bind_clock`
   (FastAPI middleware binds ``app.state.clock``; the worker binds its own);
2. the process default clock (``SystemClock`` unless a test replaces it);
3. the real system clock.

The clock only supplies *business* time. Security-sensitive timestamps
(JWT ``iat``/``exp``) deliberately keep using the real clock, so a frozen
test clock cannot mint tokens that are valid forever.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    """The real UTC wall clock."""

    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass(frozen=True)
class FrozenClock:
    """A clock pinned to one instant (tests, deterministic demo scripts)."""

    instant: datetime

    def __post_init__(self) -> None:
        if self.instant.tzinfo is None:
            raise ValueError("FrozenClock requires a timezone-aware datetime")
        object.__setattr__(self, "instant", self.instant.astimezone(UTC))

    def now(self) -> datetime:
        return self.instant


_default_clock: Clock = SystemClock()
_active_clock: ContextVar[Clock | None] = ContextVar("active_clock", default=None)


def current_clock() -> Clock:
    return _active_clock.get() or _default_clock


def utcnow() -> datetime:
    """Business "now": aware UTC from the active clock."""
    return current_clock().now()


def bind_clock(clock: Clock) -> Token[Clock | None]:
    return _active_clock.set(clock)


def reset_clock(token: Token[Clock | None]) -> None:
    _active_clock.reset(token)


@contextmanager
def use_clock(clock: Clock) -> Iterator[Clock]:
    """Bind ``clock`` for the duration of the block (worker cycles, tests)."""
    token = bind_clock(clock)
    try:
        yield clock
    finally:
        reset_clock(token)


def set_default_clock(clock: Clock) -> None:
    """Replace the process default (test helper; restore with reset_default_clock)."""
    global _default_clock
    _default_clock = clock


def reset_default_clock() -> None:
    global _default_clock
    _default_clock = SystemClock()


def get_clock(request) -> Clock:  # FastAPI dependency (no annotation to avoid import cycle)
    """FastAPI dependency: the app's clock, or the active/default clock."""
    return getattr(request.app.state, "clock", None) or current_clock()
