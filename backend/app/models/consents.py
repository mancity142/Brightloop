"""Consent ledger (Stage E Phase 36): append-only record of consent events.

GDPR Art. 7(1) puts the burden of *proving* consent on the controller, so
consent history is retained even after erasure (the rows keep pointing at
the anonymized user, same policy as the financial records - see
``app/services/gdpr.py``). Every grant/withdraw is a new row; the current
state per consent type is the newest row.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ConsentType(enum.StrEnum):
    terms = "terms"
    marketing_email = "marketing_email"


class Consent(Base):
    __tablename__ = "consents"
    __table_args__ = (
        Index("ix_consents_user_type_created", "user_id", "consent_type", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Monotonic insertion sequence: the ONLY correct tiebreak for history
    # ordering. Random-UUID ``id`` is not insertion-ordered, so two events
    # with an equal created_at (sub-millisecond apart - observed on CI,
    # CI #16) order nondeterministically. The seq is airtight.
    # The migration creates this as an IDENTITY column, which already generates
    # unique values; no separate UNIQUE constraint exists in the database
    # (Sprint 4: ``alembic check`` now runs in CI and caught the drift).
    seq: Mapped[int] = mapped_column(BigInteger, Identity(), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"), nullable=False
    )
    # native_enum=False stores a plain VARCHAR but coerces strings back to
    # the enum on load (the codebase-wide pattern; a raw String column
    # returns plain strings and breaks every ``.value`` access downstream).
    consent_type: Mapped[ConsentType] = mapped_column(
        Enum(ConsentType, native_enum=False, length=50), nullable=False
    )
    granted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Where the event came from (e.g. "self_service", "registration").
    source: Mapped[str] = mapped_column(String(50), nullable=False, default="self_service")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
