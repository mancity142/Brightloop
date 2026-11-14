"""bank statements (reconciliation, DECISIONS-029)

Revision ID: 0010_reconciliation
Revises: 0009_refunds
Create Date: 2026-11-14
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0010_reconciliation"
down_revision = "0009_refunds"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bank_statements",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("imported_by_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["imported_by_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("content_hash"),
    )
    op.create_index("ix_bank_statements_created", "bank_statements", ["created_at"])

    op.create_table(
        "bank_statement_rows",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("statement_id", sa.Uuid(), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("occurred_on", sa.Date(), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "matched",
                "unmatched",
                "ambiguous",
                "amount_mismatch",
                name="statementrowstatus",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("invoice_id", sa.Uuid(), nullable=True),
        sa.Column("payment_id", sa.Uuid(), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(["statement_id"], ["bank_statements.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["invoice_id"], ["invoices.id"]),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_statement_rows_statement_line",
        "bank_statement_rows",
        ["statement_id", "line_number"],
    )
    op.create_index("ix_statement_rows_status", "bank_statement_rows", ["status"])


def downgrade() -> None:
    op.drop_index("ix_statement_rows_status", table_name="bank_statement_rows")
    op.drop_index("ix_statement_rows_statement_line", table_name="bank_statement_rows")
    op.drop_table("bank_statement_rows")
    op.drop_index("ix_bank_statements_created", table_name="bank_statements")
    op.drop_table("bank_statements")
