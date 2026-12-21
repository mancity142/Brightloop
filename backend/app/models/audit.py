"""Append-only audit log for money/state changes (Phase 59).

Rows are written by PostgreSQL triggers, never by application code. The
trigger copies ``OLD``/``NEW`` into ``before_state``/``after_state`` and reads
the transaction-local ``app.actor`` / ``app.correlation_id`` settings so a
change records the admin, webhook or worker that caused it. A second trigger
on this table rejects UPDATE, DELETE and TRUNCATE.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    Identity,
    Index,
    MetaData,
    String,
    Uuid,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, mapped_column

from app.core.audit_ddl import (
    AUDIT_FUNCTION_STATEMENTS,
    AUDITED_TABLES,
    audit_trigger_statements,
)
from app.core.credit_note_immutability import (
    CREDIT_NOTE_IMMUTABILITY_FUNCTION_STATEMENTS,
    credit_note_immutability_statements,
)
from app.core.db import Base
from app.core.invoice_immutability import (
    INVOICE_IMMUTABILITY_FUNCTION_STATEMENTS,
    invoice_immutability_statements,
)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_entity", "entity_type", "entity_id", "id"),
        Index("ix_audit_logs_actor", "actor_id", "id"),
        Index("ix_audit_logs_occurred", "occurred_at"),
    )

    # Monotonic identity is the cursor and the correct ordering tiebreak.
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Who. ``actor_id`` is a plain UUID (not a FK): deleting or anonymizing a
    # user must not remove or cascade the audit trail. ``actor_role`` and
    # ``source`` keep the row meaningful even after the user is gone.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    actor_role: Mapped[str | None] = mapped_column(String(20), nullable=True)
    source: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'system'")
    )

    # Correlation. Request id is the HTTP request; worker id is one cycle.
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # What. ``entity_type`` is the table name; ``entity_id`` is its id as text
    # (UUIDs today, but text keeps the log usable for non-UUID keys later).
    action: Mapped[str] = mapped_column(String(10), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)

    before_state: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    after_state: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)


@event.listens_for(Base.metadata, "after_create")
def _install_audit_triggers(
    target: MetaData, connection: Connection, **kw: Any
) -> None:
    """Install triggers whenever the schema is created directly (tests).

    Production uses the Alembic migration. This listener keeps the disposable
    test database faithful to production instead of testing a schema without
    the audit mechanism.
    """
    created_tables = kw.get("tables")
    if created_tables is None:
        created = set(target.tables.keys())
    else:
        created = {table.name for table in created_tables}
    if "audit_logs" not in created:
        return

    for statement in AUDIT_FUNCTION_STATEMENTS:
        connection.execute(text(statement))
    for statement in audit_trigger_statements(
        table for table in AUDITED_TABLES if table in created
    ):
        connection.execute(text(statement))
    # Phase 74: issued invoices and their lines are immutable documents. The
    # trigger is installed here as well so the disposable test schema matches
    # production instead of testing a weaker database.
    invoice_tables = {"invoices", "invoice_line_items"}
    if invoice_tables <= created:
        for statement in INVOICE_IMMUTABILITY_FUNCTION_STATEMENTS:
            connection.execute(text(statement))
        for statement in invoice_immutability_statements(invoice_tables):
            connection.execute(text(statement))
    # Sprint 3: credit notes are immutable documents like invoices.
    credit_note_tables = {"refunds", "credit_note_lines"}
    if credit_note_tables <= created:
        for statement in CREDIT_NOTE_IMMUTABILITY_FUNCTION_STATEMENTS:
            connection.execute(text(statement))
        for statement in credit_note_immutability_statements(credit_note_tables):
            connection.execute(text(statement))
