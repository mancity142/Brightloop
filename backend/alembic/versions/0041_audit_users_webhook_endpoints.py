"""audit user privilege and webhook secret changes

Revision ID: 0041_audit_users_webhooks
Revises: 0040_revenue_recognition
Create Date: 2026-12-12

Sprint 3 closes two audit gaps: a role/is_active change on a user and a
webhook signing-secret or URL change were invisible to the append-only audit
log. Both tables now get the same row-change trigger as the money tables.

Audit rows must never become a second copy of a credential. The trigger
function is replaced with a redacting version:

- ``users`` rows record only ``id``, ``role`` and ``is_active`` - never the
  password hash, email or name;
- ``webhook_endpoints`` rows drop ``secret_encrypted`` and record an
  ``md5`` fingerprint instead, which proves a rotation happened without
  disclosing either secret.

The downgrade restores the 0018 function exactly (all other audited tables are
unaffected either way, because only the redacted branches change).
"""
from __future__ import annotations

from alembic import op


revision = "0041_audit_users_webhooks"
down_revision = "0040_revenue_recognition"
branch_labels = None
depends_on = None


_AUDITED_TABLES = ("users", "webhook_endpoints")

_REDACTING_AUDIT_FUNCTION = """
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
        CASE WHEN TG_OP IN ('UPDATE', 'DELETE') THEN
            CASE TG_TABLE_NAME
                WHEN 'users' THEN jsonb_build_object(
                    'id', to_jsonb(OLD)->'id',
                    'role', to_jsonb(OLD)->'role',
                    'is_active', to_jsonb(OLD)->'is_active'
                )
                WHEN 'webhook_endpoints' THEN
                    (to_jsonb(OLD) - 'secret_encrypted')
                    || jsonb_build_object(
                        'secret_fingerprint',
                        md5(to_jsonb(OLD)->>'secret_encrypted')
                    )
                ELSE to_jsonb(OLD)
            END
        ELSE NULL END,
        CASE WHEN TG_OP IN ('INSERT', 'UPDATE') THEN
            CASE TG_TABLE_NAME
                WHEN 'users' THEN jsonb_build_object(
                    'id', to_jsonb(NEW)->'id',
                    'role', to_jsonb(NEW)->'role',
                    'is_active', to_jsonb(NEW)->'is_active'
                )
                WHEN 'webhook_endpoints' THEN
                    (to_jsonb(NEW) - 'secret_encrypted')
                    || jsonb_build_object(
                        'secret_fingerprint',
                        md5(to_jsonb(NEW)->>'secret_encrypted')
                    )
                ELSE to_jsonb(NEW)
            END
        ELSE NULL END
    );

    RETURN NULL;
END;
$$;
""".strip()

_RESTORED_0018_AUDIT_FUNCTION = """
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


def upgrade() -> None:
    op.execute(_REDACTING_AUDIT_FUNCTION)
    for table in _AUDITED_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS audit_{table}_row_change ON {table}")
        op.execute(
            f"CREATE TRIGGER audit_{table}_row_change "
            f"AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION audit_row_change()"
        )


def downgrade() -> None:
    for table in _AUDITED_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS audit_{table}_row_change ON {table}")
    op.execute(_RESTORED_0018_AUDIT_FUNCTION)
