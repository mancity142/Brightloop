"""churn model artifacts, prediction logs and live monitoring

Revision ID: 0042_churn_model
Revises: 0041_audit_users_webhooks
Create Date: 2026-12-22

Sprint 4 makes a promoted churn model servable without weakening the rule:

- ``churn_model_artifacts`` stores versioned, immutable model payloads (scaler,
  weights, bias, metrics, score-bin reference). A partial unique index allows
  at most one active artifact at a time.
- ``churn_prediction_logs`` stores the active model's daily predictions so
  drift (PSI, feature shift) and matured-outcome calibration can be measured
  from committed rows.
- The artifact table joins ``AUDITED_TABLES`` via a row-change trigger.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0042_churn_model"
down_revision = "0041_audit_users_webhooks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "churn_model_artifacts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("algorithm", sa.String(length=40), nullable=False),
        sa.Column("features", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("artifact", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("activated_by_id", sa.Uuid(), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["churn_evaluation_runs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["activated_by_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("version", name="uq_churn_model_artifacts_version"),
        sa.UniqueConstraint("run_id", name="uq_churn_model_artifact_run"),
    )
    op.create_index(
        "ix_churn_model_artifacts_created",
        "churn_model_artifacts",
        ["created_at"],
    )
    op.create_index(
        "uq_churn_model_artifact_active",
        "churn_model_artifacts",
        ["active"],
        unique=True,
        postgresql_where=sa.text("active"),
    )
    op.create_table(
        "churn_prediction_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("model_id", sa.Uuid(), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("rule_score", sa.Integer(), nullable=False),
        sa.Column("probability", sa.Float(), nullable=False),
        sa.Column("features", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "rule_score >= 0 AND rule_score <= 100",
            name="ck_churn_prediction_rule_score",
        ),
        sa.CheckConstraint(
            "probability >= 0 AND probability <= 1",
            name="ck_churn_prediction_probability",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"], ["users.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["model_id"], ["churn_model_artifacts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "customer_id",
            "snapshot_date",
            "model_id",
            name="uq_churn_prediction_customer_day_model",
        ),
    )
    op.create_index(
        "ix_churn_predictions_model_day",
        "churn_prediction_logs",
        ["model_id", "snapshot_date"],
    )
    op.create_index(
        "ix_churn_predictions_customer",
        "churn_prediction_logs",
        ["customer_id", "snapshot_date"],
    )
    op.execute(
        "CREATE TRIGGER audit_churn_model_artifacts_row_change "
        "AFTER INSERT OR UPDATE OR DELETE ON churn_model_artifacts "
        "FOR EACH ROW EXECUTE FUNCTION audit_row_change()"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS audit_churn_model_artifacts_row_change "
        "ON churn_model_artifacts"
    )
    op.drop_index(
        "ix_churn_predictions_customer", table_name="churn_prediction_logs"
    )
    op.drop_index(
        "ix_churn_predictions_model_day", table_name="churn_prediction_logs"
    )
    op.drop_table("churn_prediction_logs")
    op.drop_index(
        "uq_churn_model_artifact_active", table_name="churn_model_artifacts"
    )
    op.drop_index(
        "ix_churn_model_artifacts_created", table_name="churn_model_artifacts"
    )
    op.drop_table("churn_model_artifacts")
