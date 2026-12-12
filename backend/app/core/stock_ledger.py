"""PostgreSQL DDL that makes stock movements append-only (Phase 78).

The stock ledger is evidence for inventory changes: an operator must be able
to reconstruct how ``product_variants.stock_on_hand`` reached its current
value. Application code only inserts; this trigger makes a direct SQL
``UPDATE``/``DELETE``/``TRUNCATE`` fail as well.

The same statements are used by ``Base.metadata.create_all`` (tests) and by
the ``0037_variant_inventory`` migration. Keep them in sync; the migration
contains a pinned copy so a later edit here cannot silently rewrite history.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Connection

from app.core.db import Base

STOCK_MOVEMENT_APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION stock_movements_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'stock_movements is append-only: % is forbidden', TG_OP;
    RETURN NULL;
END;
$$;
""".strip()


def stock_ledger_statements(
    tables: Iterable[str] | None = None,
) -> list[str]:
    """DDL that installs the stock-ledger append-only triggers."""
    selected = {"stock_movements"} if tables is None else set(tables)
    statements: list[str] = []
    if "stock_movements" in selected:
        statements.extend(
            [
                "DROP TRIGGER IF EXISTS stock_movements_append_only "
                "ON stock_movements",
                (
                    "CREATE TRIGGER stock_movements_append_only "
                    "BEFORE UPDATE OR DELETE ON stock_movements "
                    "FOR EACH ROW EXECUTE FUNCTION stock_movements_append_only()"
                ),
                "DROP TRIGGER IF EXISTS stock_movements_no_truncate "
                "ON stock_movements",
                (
                    "CREATE TRIGGER stock_movements_no_truncate "
                    "BEFORE TRUNCATE ON stock_movements "
                    "FOR EACH STATEMENT EXECUTE FUNCTION "
                    "stock_movements_append_only()"
                ),
            ]
        )
    return statements


@event.listens_for(Base.metadata, "after_create")
def _install_stock_ledger(
    target: Any, connection: Connection, **kw: Any
) -> None:
    """Install the trigger whenever the schema is created directly (tests)."""
    created_tables = kw.get("tables")
    if created_tables is None:
        created = set(target.tables.keys())
    else:
        created = {table.name for table in created_tables}
    if "stock_movements" not in created:
        return
    connection.execute(text(STOCK_MOVEMENT_APPEND_ONLY_FUNCTION))
    for statement in stock_ledger_statements({"stock_movements"}):
        connection.execute(text(statement))
