"""Phase 47 tests: the transactional email outbox."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.db import get_session_factory
from app.models.outbox import OutboxEmail, OutboxStatus
from app.services.email import InMemoryEmailSender
from app.services.outbox import MAX_ATTEMPTS, drain_outbox, enqueue_email
from app.services.retention import purge_outbox


class _BrokenSender:
    def send(self, to: str, subject: str, body: str) -> None:
        raise OSError("smtp down")


def _session():
    return get_session_factory()()


def _queue(*, subject: str = "Hello", body: str = "Body") -> None:
    session = _session()
    try:
        enqueue_email(session, to="person@example.com", subject=subject, body=body)
        session.commit()
    finally:
        session.close()


def _row() -> OutboxEmail:
    session = _session()
    try:
        row = session.scalar(select(OutboxEmail).order_by(OutboxEmail.created_at))
        assert row is not None
        return row
    finally:
        session.close()


def test_enqueue_rolls_back_with_the_business_transaction(
    client: TestClient,
) -> None:
    """An uncommitted email can never be delivered (the core promise)."""
    sender = InMemoryEmailSender()
    session = _session()
    other = _session()
    try:
        enqueue_email(
            session, to="person@example.com", subject="Hello", body="Body"
        )
        assert session.info["outbox_ids"]  # request middleware would drain these
        # Another session cannot see - let alone deliver - the row.
        assert drain_outbox(other, sender)["claimed"] == 0
        session.rollback()
    finally:
        other.close()
        session.close()
    assert sender.sent == []
    assert _row_count() == 0


def _row_count() -> int:
    session = _session()
    try:
        return len(session.scalars(select(OutboxEmail)).all())
    finally:
        session.close()


def test_committed_email_is_delivered_once_and_body_is_blanked(
    client: TestClient,
) -> None:
    _queue(subject="Reset", body="https://example.test/?token=secret")
    sender = InMemoryEmailSender()
    session = _session()
    try:
        stats = drain_outbox(session, sender)
    finally:
        session.close()

    assert stats["sent"] == 1
    assert sender.sent == [
        {
            "to": "person@example.com",
            "subject": "Reset",
            "body": "https://example.test/?token=secret",
        }
    ]

    row = _row()
    assert row.status == OutboxStatus.sent
    assert row.sent_at is not None
    assert row.attempts == 1
    assert row.body == ""  # the token does not outlive delivery

    # A second drain delivers nothing: no duplicates.
    session = _session()
    try:
        assert drain_outbox(session, sender)["claimed"] == 0
    finally:
        session.close()
    assert len(sender.sent) == 1


def test_failures_back_off_then_go_dead(client: TestClient) -> None:
    _queue()
    session = _session()
    try:
        now = datetime.now(UTC)
        first = drain_outbox(session, _BrokenSender(), now=now)
        assert first["retried"] == 1

        row = session.scalar(select(OutboxEmail))
        assert row is not None
        assert row.status == OutboxStatus.pending
        assert row.attempts == 1
        assert row.last_error is not None and "OSError" in row.last_error
        assert row.available_at > now  # backoff scheduled

        # Nothing is due before the backoff elapses.
        assert drain_outbox(session, _BrokenSender(), now=now)["claimed"] == 0
    finally:
        session.close()

    # Keep failing until the row is declared dead.
    for _ in range(MAX_ATTEMPTS - 1):
        session = _session()
        try:
            drain_outbox(
                session,
                _BrokenSender(),
                now=datetime.now(UTC) + timedelta(hours=2),
            )
        finally:
            session.close()

    row = _row()
    assert row.status == OutboxStatus.dead
    assert row.attempts == MAX_ATTEMPTS
    assert row.body == ""  # never deliverable: payload dropped


def test_healed_sender_delivers_a_retried_row(client: TestClient) -> None:
    _queue()
    session = _session()
    try:
        drain_outbox(session, _BrokenSender(), now=datetime.now(UTC))
    finally:
        session.close()

    sender = InMemoryEmailSender()
    session = _session()
    try:
        stats = drain_outbox(
            session, sender, now=datetime.now(UTC) + timedelta(minutes=5)
        )
    finally:
        session.close()
    assert stats["sent"] == 1
    assert len(sender.sent) == 1
    assert _row().status == OutboxStatus.sent


def test_stale_sending_claims_are_reclaimed(client: TestClient) -> None:
    _queue()
    session = _session()
    try:
        row = session.scalar(select(OutboxEmail))
        assert row is not None
        row.status = OutboxStatus.sending
        row.claimed_at = datetime.now(UTC) - timedelta(minutes=11)
        session.commit()

        sender = InMemoryEmailSender()
        stats = drain_outbox(session, sender)
        assert stats["sent"] == 1
    finally:
        session.close()
    assert _row().status == OutboxStatus.sent


def test_purge_only_removes_old_terminal_rows(client: TestClient) -> None:
    session = _session()
    try:
        old = datetime.now(UTC) - timedelta(days=90)
        session.add_all(
            [
                OutboxEmail(
                    to_email="a@example.com", subject="s", body="",
                    status=OutboxStatus.sent, attempts=1, created_at=old,
                ),
                OutboxEmail(
                    to_email="b@example.com", subject="s", body="",
                    status=OutboxStatus.dead, attempts=5, created_at=old,
                ),
                OutboxEmail(
                    to_email="c@example.com", subject="s", body="pending",
                    status=OutboxStatus.pending, attempts=0, created_at=old,
                ),
            ]
        )
        session.commit()
        assert purge_outbox(session) == 2
        session.commit()
        remaining = session.scalars(select(OutboxEmail)).all()
        assert [row.to_email for row in remaining] == ["c@example.com"]
    finally:
        session.close()


def test_real_smtp_failure_is_recorded_as_retryable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the SMTP sender must raise, or the outbox lies.

    The old sender swallowed delivery errors, which would make the outbox
    mark a never-delivered email ``sent`` and silently drop it. This test
    exercises the real ``SmtpEmailSender`` (not a stub) so the contract is
    pinned at the boundary where it broke.
    """
    from app.core.config import get_settings
    from app.services.email import SmtpEmailSender

    def _boom(*args: object, **kwargs: object) -> None:
        raise OSError("smtp down")

    _queue()
    monkeypatch.setattr("smtplib.SMTP", _boom)
    session = _session()
    try:
        stats = drain_outbox(session, SmtpEmailSender(get_settings()))
    finally:
        session.close()

    assert stats["retried"] == 1
    row = _row()
    assert row.status == OutboxStatus.pending  # retry scheduled, not "sent"
    assert row.attempts == 1
    assert row.last_error is not None and "OSError" in row.last_error
    assert row.body != ""  # still deliverable once SMTP is back


def test_password_reset_email_is_delivered_after_commit(
    client: TestClient, email_sender
) -> None:
    """The HTTP path: enqueue in the request transaction, deliver post-commit."""
    register = client.post(
        "/api/v1/auth/register",
        json={
            "email": "outbox-reset@example.com",
            "password": "Str0ng!Pass",
            "full_name": "Outbox User",
        },
    )
    assert register.status_code == 201, register.text

    resp = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "outbox-reset@example.com"},
    )
    assert resp.status_code == 200

    assert len(email_sender.sent) == 1
    assert email_sender.sent[0]["to"] == "outbox-reset@example.com"
    assert "token=" in email_sender.sent[0]["body"]

    row = _row()
    assert row.status == OutboxStatus.sent
    assert row.body == ""
