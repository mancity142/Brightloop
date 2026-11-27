"""Phase 60: the worker must stop the scheduler gracefully on SIGTERM.

Docker sends SIGTERM and waits ``stop_grace_period`` before SIGKILL. The
handler must call ``scheduler.shutdown(wait=True)`` so an in-flight billing or
webhook cycle can commit rather than being torn down mid-transaction.
"""

from __future__ import annotations

import signal

import pytest

from app import worker


class _FakeScheduler:
    def __init__(self, *, running: bool = True) -> None:
        self.running = running
        self.calls: list[bool] = []

    def shutdown(self, *, wait: bool = True) -> None:
        self.calls.append(wait)
        self.running = False


def test_shutdown_waits_for_a_running_cycle() -> None:
    scheduler = _FakeScheduler()

    worker._shutdown_scheduler(scheduler)

    assert scheduler.calls == [True]


def test_shutdown_is_a_noop_when_already_stopped() -> None:
    scheduler = _FakeScheduler(running=False)

    worker._shutdown_scheduler(scheduler)

    assert scheduler.calls == []


def test_sigterm_handler_requests_a_graceful_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scheduler = _FakeScheduler()
    handlers: dict[int, object] = {}

    def fake_signal(signum: int, handler: object) -> None:
        handlers[signum] = handler

    monkeypatch.setattr(worker.signal, "signal", fake_signal)

    worker._install_signal_handlers(scheduler)
    assert set(handlers) == {signal.SIGTERM, signal.SIGINT}

    term = handlers[signal.SIGTERM]
    assert callable(term)
    term(signal.SIGTERM, None)  # type: ignore[operator]

    assert scheduler.calls == [True]
