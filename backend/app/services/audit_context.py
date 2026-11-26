"""Transaction-local audit context (Phase 59).

PostgreSQL triggers read these settings when a money/state row changes:

- ``app.actor``: JSON object ``{"id": "...", "role": "...", "source": "..."}``
- ``app.correlation_id``: request id or worker-cycle id
- ``app.request_id``: HTTP request id when there is one

``set_config(name, value, true)`` is the parameter-safe equivalent of
``SET LOCAL``: it is scoped to the current transaction and disappears on
commit or rollback, so a pooled connection cannot leak an actor into the next
request.
"""

from __future__ import annotations

import json
from typing import Final

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.user import User

SOURCE_API: Final = "api"
SOURCE_WEBHOOK: Final = "webhook"
SOURCE_WORKER: Final = "worker"
SOURCE_SYSTEM: Final = "system"

# One statement, one round trip: all three settings are transaction-local.
_SET_CONTEXT = text(
    "SELECT set_config('app.actor', :actor, true),"
    " set_config('app.correlation_id', coalesce(:correlation_id, ''), true),"
    " set_config('app.request_id', coalesce(:request_id, ''), true)"
)


def set_audit_context(
    session: Session,
    *,
    actor: User | None = None,
    source: str = SOURCE_SYSTEM,
    correlation_id: str | None = None,
    request_id: str | None = None,
) -> None:
    """Bind who/where for every audit trigger firing in this transaction.

    An unauthenticated API request still records ``source="api"`` with no
    actor; gateway webhooks record ``source="webhook"``; the worker records
    ``source="worker"`` and a per-cycle correlation id.
    """
    payload: dict[str, str] = {"source": source}
    if actor is not None:
        payload["id"] = str(actor.id)
        payload["role"] = actor.role.value

    session.execute(
        _SET_CONTEXT,
        {
            "actor": json.dumps(payload, separators=(",", ":")),
            "correlation_id": correlation_id,
            "request_id": request_id,
        },
    )
