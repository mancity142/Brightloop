"""Transactional outbox for outbound email (Phase 47).

Every email the platform sends is first written to ``outbox_emails`` in
the same transaction as the business change that triggered it (a reset
token row, a dunning attempt). Delivery happens only after that
transaction commits, so an email can never describe state that is not
durable. Failed deliveries are retried with exponential backoff by the
worker, which makes SMTP outages a delay rather than a lost email.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Enum,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class OutboxStatus(enum.StrEnum):
    pending = "pending"
    sending = "sending"
    sent = "sent"
    dead = "dead"


class OutboxEmail(Base):
    __tablename__ = "outbox_emails"
    __table_args__ = (
        Index("ix_outbox_status_available", "status", "available_at"),
        Index("ix_outbox_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    to_email: Mapped[str] = mapped_column(String(320), nullable=False)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    # Blanked once the row reaches a terminal state (sent/dead): password
    # reset bodies carry a live token, so the payload must not outlive its
    # delivery window (DECISIONS-054).
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # Optional attachment (invoice PDFs). The bytes are blanked on terminal
    # rows for the same reason as the body: they carry customer data.
    attachment_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    attachment_content_type: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    attachment_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    status: Mapped[OutboxStatus] = mapped_column(
        Enum(
            OutboxStatus,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=OutboxStatus.pending,
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # When the next delivery attempt may start (backoff for retries).
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Set while a worker owns the row; stale values are reclaimed so a
    # crashed worker cannot strand an email forever.
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
