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
from app.core.metrics import increment_counter

logger = structlog.get_logger(__name__)


class EmailSender(Protocol):
    def send(self, to: str, subject: str, body: str) -> None: ...


class InMemoryEmailSender:
    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    def send(self, to: str, subject: str, body: str) -> None:
        self.sent.append({"to": to, "subject": subject, "body": body})
        increment_counter("bl_email_send_total", result="sent")


class SmtpEmailSender:
    """Real SMTP delivery with optional AUTH and TLS (none | starttls | ssl).

    Delivery failures are logged at error level and swallowed: callers
    return a generic response either way (no user enumeration via error
    codes), and an SMTP outage must not 500 a password-reset request.
    Operators watch the ``email_send_failed`` log signal.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def send(self, to: str, subject: str, body: str) -> None:
        message = (
            f"From: {self._settings.email_from}\r\nTo: {to}\r\n"
            f"Subject: {subject}\r\n\r\n{body}"
        )
        try:
            s: smtplib.SMTP
            if self._settings.smtp_tls == "ssl":
                s = smtplib.SMTP_SSL(
                    self._settings.smtp_host, self._settings.smtp_port, timeout=10
                )
            else:
                s = smtplib.SMTP(
                    self._settings.smtp_host, self._settings.smtp_port, timeout=10
                )
            with s:
                if self._settings.smtp_tls == "starttls":
                    s.starttls()
                if self._settings.smtp_user and self._settings.smtp_password:
                    s.login(self._settings.smtp_user, self._settings.smtp_password)
                s.sendmail(self._settings.email_from, [to], message)
        except Exception:
            # Surfaced in logs for operators; never a 5xx for the caller.
            logger.error("email_send_failed", to=to, subject=subject)
            increment_counter(
                "bl_email_send_total", result="failed"
            )
            return
        increment_counter("bl_email_send_total", result="sent")


def build_email_sender(settings: Settings) -> EmailSender:
    if settings.app_env == "test":
        return InMemoryEmailSender()
    return SmtpEmailSender(settings)
