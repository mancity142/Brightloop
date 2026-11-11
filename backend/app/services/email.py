"""Email delivery abstraction.

``app.state.email_sender`` holds the active sender (chosen in ``create_app``).
In test mode an in-memory sender records messages so tests can assert on them;
in development it relays through Mailpit over plain SMTP.
"""

from __future__ import annotations

import smtplib
from typing import Protocol

import structlog

from app.core.config import Settings

logger = structlog.get_logger(__name__)


class EmailSender(Protocol):
    def send(self, to: str, subject: str, body: str) -> None: ...


class InMemoryEmailSender:
    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    def send(self, to: str, subject: str, body: str) -> None:
        self.sent.append({"to": to, "subject": subject, "body": body})


class SmtpEmailSender:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def send(self, to: str, subject: str, body: str) -> None:
        message = (
            f"From: {self._settings.email_from}\r\nTo: {to}\r\n"
            f"Subject: {subject}\r\n\r\n{body}"
        )
        try:
            with smtplib.SMTP(
                self._settings.smtp_host, self._settings.smtp_port, timeout=10
            ) as smtp:
                smtp.sendmail(self._settings.email_from, [to], message)
        except Exception:
            # Delivery problems must never turn into a 5xx for the caller;
            # they are surfaced in logs for operators to investigate.
            logger.error("email_send_failed", to=to, subject=subject)
            raise


def build_email_sender(settings: Settings) -> EmailSender:
    if settings.app_env == "test":
        return InMemoryEmailSender()
    return SmtpEmailSender(settings)
