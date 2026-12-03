"""Copilot action proposals: propose, confirm, cancel (Phase 67).

The read-only copilot never mutates anything. An *action* is a two-step
workflow instead:

1. a staff member proposes a whitelisted action against a concrete object;
2. a human confirms it, and only then does the existing service perform the
   change.

The proposal row is the audit evidence: it records the action, the exact
arguments, who proposed it, who decided, when, and the resulting state. The
underlying mutation (for example a subscription status change) is separately
audited by the existing database trigger, because the business table remains
the source of truth.

Rows are not deleted. A confirmed or cancelled proposal stays forever; a
proposal whose TTL elapsed is reported as ``expired`` without being edited, so
the history cannot be rewritten by a cleanup job.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class CopilotActionKind(enum.StrEnum):
    pause_subscription = "pause_subscription"
    resume_subscription = "resume_subscription"


class CopilotActionStatus(enum.StrEnum):
    proposed = "proposed"
    confirmed = "confirmed"
    cancelled = "cancelled"


class CopilotActionProposal(Base):
    __tablename__ = "copilot_action_proposals"
    __table_args__ = (
        CheckConstraint(
            "action IN ('pause_subscription', 'resume_subscription')",
            name="ck_copilot_actions_action",
        ),
        CheckConstraint(
            "status IN ('proposed', 'confirmed', 'cancelled')",
            name="ck_copilot_actions_status",
        ),
        Index("ix_copilot_actions_status_expires", "status", "expires_at"),
        Index("ix_copilot_actions_proposer", "proposed_by_id", "proposed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    action: Mapped[CopilotActionKind] = mapped_column(
        Enum(
            CopilotActionKind,
            native_enum=False,
            length=40,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
    )
    # Validated, typed arguments stored verbatim so the confirmation executes
    # exactly what was shown to the human.
    arguments: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    summary: Mapped[str] = mapped_column(String(1_000), nullable=False)
    status: Mapped[CopilotActionStatus] = mapped_column(
        Enum(
            CopilotActionStatus,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
        default=CopilotActionStatus.proposed,
    )
    proposed_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"), nullable=False
    )
    proposed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Outcome of the confirmed action, for example the subscription id and the
    # previous/new status. Never contains credentials or payment data.
    result: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)


__all__ = [
    "CopilotActionKind",
    "CopilotActionProposal",
    "CopilotActionStatus",
]
