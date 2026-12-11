"""Row-locked human-readable document numbers (Sprint 2).

Every sequence lives in ``document_counters`` and is advanced under a row
lock so two concurrent requests can never read the same value. The old
first-row bootstrap was racy: when the counter did not exist yet, both
transactions inserted it and one failed on the primary key. The
``INSERT ... ON CONFLICT DO NOTHING`` below makes the bootstrap safe before
the ``FOR UPDATE`` read.

Prefixes are document-specific: ``INV`` (invoice), ``CN`` (credit note),
``QT`` (quote) and ``SUB`` (subscription).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.invoices import DocumentCounter


def next_document_number(
    session: Session, *, name: str, prefix: str, width: int = 6
) -> str:
    """Advance and return the next ``PREFIX-000001`` number for ``name``."""
    session.execute(
        pg_insert(DocumentCounter)
        .values(name=name, value=0)
        .on_conflict_do_nothing(index_elements=[DocumentCounter.name])
    )
    counter = session.scalar(
        select(DocumentCounter)
        .where(DocumentCounter.name == name)
        .with_for_update()
    )
    if counter is None:  # pragma: no cover - the upsert above guarantees it
        counter = DocumentCounter(name=name, value=0)
        session.add(counter)
        session.flush()
    counter.value += 1
    return f"{prefix}-{counter.value:0{width}d}"
