"""Dunning attempts: the audit trail of the collection ladder (Phase 27).

One row per ladder step per invoice; the ``(invoice_id, attempt_number)``
unique constraint makes a re-run of the ladder a no-op for steps already
taken (idempotency is enforced in the database, not just in code).
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class DunningKind(enum.StrEnum):
    reminder = "reminder"
    final_notice = "final_notice"
    suspend = "suspend"


class DunningAttempt(Base):
    __tablename__ = "dunning_attempts"
    __table_args__ = (
        UniqueConstraint("invoice_id", "attempt_number", name="uq_dunning_invoice_step"),
        Index("ix_dunning_customer_created", "customer_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=False
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"), nullable=False
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    # native_enum=False (codebase pattern): coerces the stored VARCHAR back
    # to DunningKind on load. The original String(20) column returned plain
    # strings, which made ``.value`` accesses on loaded rows crash - a
    # latent bug in the GDPR dunning export this phase's ledger work
    # exposed (DECISIONS-047).
    kind: Mapped[DunningKind] = mapped_column(
        Enum(DunningKind, native_enum=False, length=20), nullable=False
    )
    # Records that a dunning email was written to the outbox in the same
    # transaction as this attempt (Phase 47). Actual delivery is the
    # outbox's job and may happen seconds later or be retried for hours;
    # true here means "durably queued", never "the recipient received it".
    email_queued: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
