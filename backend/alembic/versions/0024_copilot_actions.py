"""copilot action proposals

Revision ID: 0024_copilot_actions
Revises: 0023_plan_change_history
Create Date: 2026-12-03

Phase 67: the read-only copilot never mutates. An action is proposed with
validated arguments, then a human confirms it and the existing service performs
the change. The proposal row records who proposed, who decided, when and the
result, so the workflow is auditable independently of the business-table
trigger that records the mutation itself.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0024_copilot_actions"
down_revision = "0023_plan_change_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "copilot_action_proposals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column(
            "arguments",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("summary", sa.String(length=1000), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("proposed_by_id", sa.Uuid(), nullable=False),
        sa.Column(
            "proposed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by_id", sa.Uuid(), nullable=True),
        sa.Column(
            "decided_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "result",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.CheckConstraint(
            "action IN ('pause_subscription', 'resume_subscription')",
            name="ck_copilot_actions_action",
        ),
        sa.CheckConstraint(
            "status IN ('proposed', 'confirmed', 'cancelled')",
            name="ck_copilot_actions_status",
        ),
        sa.ForeignKeyConstraint(
            ["proposed_by_id"], ["users.id"],
            name="fk_copilot_actions_proposer",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by_id"], ["users.id"],
            name="fk_copilot_actions_decider",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_copilot_actions_status_expires",
        "copilot_action_proposals",
        ["status", "expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_copilot_actions_proposer",
        "copilot_action_proposals",
        ["proposed_by_id", "proposed_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_copilot_actions_proposer", table_name="copilot_action_proposals"
    )
    op.drop_index(
        "ix_copilot_actions_status_expires",
        table_name="copilot_action_proposals",
    )
    op.drop_table("copilot_action_proposals")
