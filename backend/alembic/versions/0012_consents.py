"""consent ledger

Revision ID: 0012_consents
Revises: 0011_dunning
Create Date: 2026-11-16

The consent ledger (Stage E Phase 36): append-only consent events.
History is retained even after account erasure - GDPR Art. 7(1) puts the
burden of proving consent on the controller.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0012_consents"
down_revision = "0011_dunning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "consents",
        sa.Column("id", sa.Uuid(), nullable=False),
        # Monotonic insertion sequence - the deterministic tiebreak for
        # history ordering when two events share a created_at (observed
        # on CI, CI #16; random-UUID ordering was nondeterministic).
        sa.Column("seq", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("consent_type", sa.String(length=50), nullable=False),
        sa.Column("granted", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_consents_user_type_created",
        "consents",
        ["user_id", "consent_type", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_consents_user_type_created", table_name="consents")
    op.drop_table("consents")
