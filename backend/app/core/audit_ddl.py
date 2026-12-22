"""PostgreSQL DDL for the append-only audit log (Phase 59).

The audit trail is deliberately database-enforced, not service-enforced:

- A row-level trigger on every money/state table copies ``OLD``/``NEW`` as
  JSONB into ``audit_logs``. Because the trigger runs inside the business
  transaction, a rolled-back write leaves no audit row and a committed write
  always has one.
- The trigger reads transaction-local settings (``app.actor``,
  ``app.correlation_id``, ``app.request_id``) so the row records who/where
  the change came from without every service having to pass an actor.
- ``audit_logs`` itself rejects UPDATE, DELETE and TRUNCATE.

The same statements are used by ``Base.metadata.create_all`` (tests) and by
the ``0018_audit_log`` migration. Keep them in sync: the migration contains
a pinned copy so a later edit here cannot silently rewrite history.
"""

from __future__ import annotations

from collections.abc import Iterable

# Money/state tables whose changes must be auditable. Ordering is irrelevant;
# each table gets its own trigger. ``audit_logs`` is intentionally absent.
AUDITED_TABLES: tuple[str, ...] = (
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
    # Phase 72: the churn gate's measurements and decisions are auditable too.
    "churn_evaluation_runs",
    "churn_promotion_reviews",
    # Sprint 4: model activation is a state change; prediction logs are
    # high-volume telemetry and deliberately not audited row-by-row.
    "churn_model_artifacts",
    # Sprint 4: refund-driven revenue schedule adjustments.
    "revenue_schedule_adjustments",
    # Sprint 4: login lockouts are state worth an audit row.
    "login_lockouts",
    # Sprint 3: privilege and integration-secret changes.
    "users",
    "webhook_endpoints",
)

AUDIT_ROW_CHANGE_FUNCTION = """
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

AUDIT_APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION audit_logs_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_logs is append-only: % is forbidden', TG_OP;
END;
$$;
""".strip()

AUDIT_FUNCTION_STATEMENTS: tuple[str, ...] = (
    AUDIT_ROW_CHANGE_FUNCTION,
    AUDIT_APPEND_ONLY_FUNCTION,
)


def audit_trigger_statements(tables: Iterable[str] | None = None) -> list[str]:
    """DDL that installs the immutability and row-change triggers.

    ``tables`` defaults to every audited table. Callers creating a partial
    schema (``create_all(tables=[...])``) pass the tables that exist.
    """
    selected = AUDITED_TABLES if tables is None else tuple(tables)
    statements = [
        "DROP TRIGGER IF EXISTS audit_logs_append_only ON audit_logs",
        "DROP TRIGGER IF EXISTS audit_logs_no_truncate ON audit_logs",
        (
            "CREATE TRIGGER audit_logs_append_only "
            "BEFORE UPDATE OR DELETE ON audit_logs "
            "FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()"
        ),
        (
            "CREATE TRIGGER audit_logs_no_truncate "
            "BEFORE TRUNCATE ON audit_logs "
            "FOR EACH STATEMENT EXECUTE FUNCTION audit_logs_append_only()"
        ),
    ]
    for table in selected:
        statements.append(f"DROP TRIGGER IF EXISTS audit_{table}_row_change ON {table}")
        statements.append(
            f"CREATE TRIGGER audit_{table}_row_change "
            f"AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION audit_row_change()"
        )
    return statements
