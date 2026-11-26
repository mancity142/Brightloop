"""append-only audit log

Revision ID: 0018_audit_log
Revises: 0017_app_ledger_depth
Create Date: 2026-11-26

Phase 59:
- ``audit_logs`` stores one immutable row per money/state mutation.
- ``audit_row_change`` triggers on the money/state tables copy OLD/NEW as
  JSONB and read the transaction-local ``app.actor`` /
  ``app.correlation_id`` settings.
- ``audit_logs_append_only`` rejects UPDATE, DELETE and TRUNCATE on the log.

The trigger SQL is pinned here on purpose: editing ``app.core.audit_ddl``
for a later phase must not silently change what this migration installs.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0018_audit_log"
down_revision = "0017_app_ledger_depth"
branch_labels = None
depends_on = None


_AUDITED_TABLES = (
    "products",
    "plans",
    "prices",
    "plan_features",
    "tax_rates",
    "discounts",
    "quotes",
    "subscriptions",
    "invoices",
    "invoice_line_items",
    "payments",
    "refunds",
    "dunning_attempts",
    "bank_statements",
    "bank_statement_rows",
)

_AUDIT_ROW_CHANGE_FUNCTION = """
CREATE OR REPLACE FUNCTION audit_row_change() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    actor jsonb;
    actor_id uuid;
    actor_role text;
    source text;
    correlation_id text;
    request_id text;
    entity_id text;
BEGIN
    actor := nullif(current_setting('app.actor', true), '')::jsonb;
    IF actor IS NULL THEN
        actor := '{}'::jsonb;
    END IF;

    actor_id := nullif(actor->>'id', '')::uuid;
    actor_role := nullif(actor->>'role', '');
    source := coalesce(nullif(actor->>'source', ''), 'system');
    correlation_id := nullif(current_setting('app.correlation_id', true), '');
    request_id := nullif(current_setting('app.request_id', true), '');

    IF TG_OP = 'DELETE' THEN
        entity_id := to_jsonb(OLD)->>'id';
    ELSE
        entity_id := to_jsonb(NEW)->>'id';
    END IF;

    INSERT INTO audit_logs (
        actor_id, actor_role, source, correlation_id, request_id,
        action, entity_type, entity_id, before_state, after_state
    ) VALUES (
        actor_id, actor_role, source, correlation_id, request_id,
        lower(TG_OP), TG_TABLE_NAME, entity_id,
        CASE WHEN TG_OP IN ('UPDATE', 'DELETE') THEN to_jsonb(OLD) ELSE NULL END,
        CASE WHEN TG_OP IN ('INSERT', 'UPDATE') THEN to_jsonb(NEW) ELSE NULL END
    );

    RETURN NULL;
END;
$$;
""".strip()

_AUDIT_APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION audit_logs_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_logs is append-only: % is forbidden', TG_OP;
END;
$$;
""".strip()


def upgrade() -> None:
    op.create_table(
        "audit_logs",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("actor_role", sa.String(length=20), nullable=True),
        sa.Column(
            "source",
            sa.String(length=20),
            server_default=sa.text("'system'"),
            nullable=False,
        ),
        sa.Column("correlation_id", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("action", sa.String(length=10), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=False),
        sa.Column(
            "before_state",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "after_state",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_audit_logs_entity",
        "audit_logs",
        ["entity_type", "entity_id", "id"],
    )
    op.create_index("ix_audit_logs_actor", "audit_logs", ["actor_id", "id"])
    op.create_index("ix_audit_logs_occurred", "audit_logs", ["occurred_at"])

    op.execute(_AUDIT_ROW_CHANGE_FUNCTION)
    op.execute(_AUDIT_APPEND_ONLY_FUNCTION)

    op.execute(
        "CREATE TRIGGER audit_logs_append_only "
        "BEFORE UPDATE OR DELETE ON audit_logs "
        "FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()"
    )
    op.execute(
        "CREATE TRIGGER audit_logs_no_truncate "
        "BEFORE TRUNCATE ON audit_logs "
        "FOR EACH STATEMENT EXECUTE FUNCTION audit_logs_append_only()"
    )
    for table in _AUDITED_TABLES:
        op.execute(
            f"CREATE TRIGGER audit_{table}_row_change "
            f"AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION audit_row_change()"
        )


def downgrade() -> None:
    for table in _AUDITED_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS audit_{table}_row_change ON {table}")
    op.execute("DROP TRIGGER IF EXISTS audit_logs_no_truncate ON audit_logs")
    op.execute("DROP TRIGGER IF EXISTS audit_logs_append_only ON audit_logs")
    op.execute("DROP FUNCTION IF EXISTS audit_row_change()")
    op.execute("DROP FUNCTION IF EXISTS audit_logs_append_only()")
    op.drop_index("ix_audit_logs_occurred", table_name="audit_logs")
    op.drop_index("ix_audit_logs_actor", table_name="audit_logs")
    op.drop_index("ix_audit_logs_entity", table_name="audit_logs")
    op.drop_table("audit_logs")
