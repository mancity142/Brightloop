"""PostgreSQL DDL that freezes credit notes (Sprint 3).

A credit note is the document that explains a refund, so it needs the same
database-level guarantees as an invoice: its header can never be rewritten and
its line items can never be updated or deleted. The application only inserts
one header (the ``Refund`` row) and its lines inside the refund transaction.

The same statements are used by ``Base.metadata.create_all`` (tests) and by the
``0038_payment_methods_credit_notes`` migration. Keep them in sync.
"""

from __future__ import annotations

from collections.abc import Iterable

CREDIT_NOTE_LINES_IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION credit_note_lines_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'credit_note_lines is immutable: % is forbidden', TG_OP;
    RETURN NULL;
END;
$$;
""".strip()

REFUNDS_IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION refunds_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'refunds is immutable: % is forbidden', TG_OP;
    RETURN NULL;
END;
$$;
""".strip()

CREDIT_NOTE_IMMUTABILITY_FUNCTION_STATEMENTS: tuple[str, ...] = (
    CREDIT_NOTE_LINES_IMMUTABLE_FUNCTION,
    REFUNDS_IMMUTABLE_FUNCTION,
)


def credit_note_immutability_statements(
    tables: Iterable[str] | None = None,
) -> list[str]:
    selected = (
        {"credit_note_lines", "refunds"} if tables is None else set(tables)
    )
    statements: list[str] = []
    if "credit_note_lines" in selected:
        statements.extend(
            [
                (
                    "DROP TRIGGER IF EXISTS credit_note_lines_immutable "
                    "ON credit_note_lines"
                ),
                (
                    "CREATE TRIGGER credit_note_lines_immutable "
                    "BEFORE UPDATE OR DELETE ON credit_note_lines "
                    "FOR EACH ROW EXECUTE FUNCTION credit_note_lines_immutable()"
                ),
            ]
        )
    if "refunds" in selected:
        statements.extend(
            [
                "DROP TRIGGER IF EXISTS refunds_immutable ON refunds",
                (
                    "CREATE TRIGGER refunds_immutable "
                    "BEFORE UPDATE OR DELETE ON refunds "
                    "FOR EACH ROW EXECUTE FUNCTION refunds_immutable()"
                ),
            ]
        )
    return statements


__all__ = [
    "CREDIT_NOTE_IMMUTABILITY_FUNCTION_STATEMENTS",
    "credit_note_immutability_statements",
]
