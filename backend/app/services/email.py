"""Email delivery abstraction.

``app.state.email_sender`` holds the active sender (chosen in ``create_app``).
In test mode an in-memory sender records messages so tests can assert on them;
in development it relays through Mailpit over plain SMTP.
"""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol

import structlog

from app.core.config import Settings
from app.core.metrics import increment_counter

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class EmailAttachment:
    filename: str
    content_type: str
    data: bytes


class EmailSender(Protocol):
    def send(
        self,
        to: str,
        subject: str,
        body: str,
        attachment: EmailAttachment | None = None,
    ) -> None: ...


class InMemoryEmailSender:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    def send(
        self,
        to: str,
        subject: str,
        body: str,
        attachment: EmailAttachment | None = None,
    ) -> None:
        message: dict[str, object] = {"to": to, "subject": subject, "body": body}
        if attachment is not None:
            message["attachment"] = attachment
        self.sent.append(message)
        increment_counter("bl_email_send_total", result="sent")


class SmtpEmailSender:
    """Real SMTP delivery with optional AUTH and TLS (none | starttls | ssl).

    Delivery failures are logged, counted, and **re-raised** (Phase 47):
    the outbox can only retry a delivery it knows failed. Callers must
    therefore not assume ``send`` succeeded - the post-commit drain and
    the worker both catch the exception, record it on the outbox row and
    schedule a retry, so an SMTP outage still never turns into a 5xx for
    the user and still never loses the message.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def send(
        self,
        to: str,
        subject: str,
        body: str,
        attachment: EmailAttachment | None = None,
    ) -> None:
        message = EmailMessage()
        message["From"] = self._settings.email_from
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
        if attachment is not None:
            maintype, _, subtype = attachment.content_type.partition("/")
            message.add_attachment(
                attachment.data,
                maintype=maintype or "application",
                subtype=subtype or "octet-stream",
                filename=attachment.filename,
            )
        try:
            s: smtplib.SMTP
            # Explicit verified context (Phase 76). Passing no context lets
            # smtplib fall back to its own defaults, and ``starttls()`` without
            # one historically allowed an unverified handshake. Both paths now
            # verify the server certificate and hostname.
            tls_context = ssl.create_default_context()
            if self._settings.smtp_tls == "ssl":
                s = smtplib.SMTP_SSL(
                    self._settings.smtp_host,
                    self._settings.smtp_port,
                    timeout=10,
                    context=tls_context,
                )
            else:
                s = smtplib.SMTP(
                    self._settings.smtp_host, self._settings.smtp_port, timeout=10
                )
            with s:
                if self._settings.smtp_tls == "starttls":
                    s.starttls(context=tls_context)
                if self._settings.smtp_user and self._settings.smtp_password:
                    s.login(self._settings.smtp_user, self._settings.smtp_password)
                s.sendmail(
                    self._settings.email_from, [to], message.as_string()
                )
        except Exception:
            # Surfaced in logs for operators and re-raised so the outbox
            # records a retryable failure instead of a false "sent".
            logger.error("email_send_failed", to=to, subject=subject)
            increment_counter("bl_email_send_total", result="failed")
            raise
        increment_counter("bl_email_send_total", result="sent")


def build_email_sender(settings: Settings) -> EmailSender:
    if settings.app_env == "test":
        return InMemoryEmailSender()
    return SmtpEmailSender(settings)
