"""Reconciliation models: imported bank statements and their rows.

A statement is an immutable, hash-identified CSV import. Each row records
what the bank reported and what the system decided to do about it
(matched / unmatched / ambiguous / amount_mismatch) - decisions are facts,
never guesses, and a row never creates more money than the statement says.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class StatementRowStatus(enum.StrEnum):
    matched = "matched"
    unmatched = "unmatched"
    ambiguous = "ambiguous"
    amount_mismatch = "amount_mismatch"


class BankStatement(Base):
    __tablename__ = "bank_statements"
    __table_args__ = (
        Index("ix_bank_statements_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    # SHA-256 of the exact uploaded content; re-imports of the same file
    # are rejected (idempotent bookkeeping, no double payments).
    content_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    imported_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BankStatementRow(Base):
    __tablename__ = "bank_statement_rows"
    __table_args__ = (
        Index("ix_statement_rows_statement_line", "statement_id", "line_number"),
        Index("ix_statement_rows_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    statement_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bank_statements.id", ondelete="RESTRICT"), nullable=False
    )
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    occurred_on: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[StatementRowStatus] = mapped_column(
        Enum(StatementRowStatus, native_enum=False, length=20,
             values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    # Populated only when the row matched an invoice and produced a payment.
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id"), nullable=True
    )
    payment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("payments.id"), nullable=True
    )
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
