"""Phase 76: SMTP delivery verifies the server certificate.

Both implicit TLS (``ssl``) and ``STARTTLS`` must pass an explicit verified
``ssl.SSLContext``. Without it, smtplib used its own defaults and the
handshake could accept an unverified certificate.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services import email as email_module
from app.services.email import SmtpEmailSender


class _FakeConnection:
    def __init__(self) -> None:
        self.starttls_kwargs: dict[str, object] | None = None
        self.logged_in = False
        self.sent = False

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def starttls(self, **kwargs: object) -> None:
        self.starttls_kwargs = kwargs

    def login(self, user: str, password: str) -> None:
        self.logged_in = True

    def sendmail(self, sender: str, recipients: list[str], message: str) -> None:
        self.sent = True


def _settings(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "email_from": "billing@example.com",
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_tls": "starttls",
        "smtp_user": "",
        "smtp_password": "",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_starttls_passes_a_verified_context(monkeypatch: pytest.MonkeyPatch) -> None:
    context = object()
    connection = _FakeConnection()
    captured: dict[str, object] = {}

    def factory() -> object:
        captured["called"] = True
        return context

    def smtp(host: str, port: int, timeout: int) -> _FakeConnection:
        return connection

    monkeypatch.setattr(email_module.ssl, "create_default_context", factory)
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp)

    SmtpEmailSender(_settings(smtp_tls="starttls")).send("to@example.com", "s", "b")

    assert captured["called"] is True
    assert connection.starttls_kwargs == {"context": context}
    assert connection.sent is True


def test_implicit_tls_passes_the_same_verified_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = object()
    connection = _FakeConnection()
    captured: dict[str, object] = {}

    def factory() -> object:
        return context

    def smtp_ssl(
        host: str, port: int, timeout: int, context: object
    ) -> _FakeConnection:
        captured.update(host=host, port=port, timeout=timeout, context=context)
        return connection

    monkeypatch.setattr(email_module.ssl, "create_default_context", factory)
    monkeypatch.setattr(email_module.smtplib, "SMTP_SSL", smtp_ssl)

    SmtpEmailSender(_settings(smtp_tls="ssl", smtp_port=465)).send(
        "to@example.com", "s", "b"
    )

    assert captured["context"] is context
    assert captured["port"] == 465
    assert connection.starttls_kwargs is None
    assert connection.sent is True


def test_plain_smtp_never_skips_authentication_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _FakeConnection()
    monkeypatch.setattr(email_module.ssl, "create_default_context", lambda: object())
    monkeypatch.setattr(
        email_module.smtplib,
        "SMTP",
        lambda host, port, timeout: connection,
    )
    SmtpEmailSender(
        _settings(smtp_tls="none", smtp_user="user", smtp_password="pass")
    ).send("to@example.com", "s", "b")
    assert connection.starttls_kwargs is None
    assert connection.logged_in is True
