"""Audit-log read service (Phase 59)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.errors import NotFoundError
from app.models.audit import AuditLog
from app.repositories.audit_repository import AuditRepository


@dataclass(frozen=True)
class AuditPage:
    items: list[AuditLog]
    # ``None`` means this is the last page. The API encodes the int as an
    # opaque cursor so clients cannot accidentally treat it as an offset.
    next_cursor: int | None


class AuditService:
    def __init__(self, session: Session) -> None:
        self._repository = AuditRepository(session)

    def list(
        self,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        actor: str | None = None,
        action: str | None = None,
        source: str | None = None,
        before_id: int | None = None,
        limit: int = 50,
    ) -> AuditPage:
        rows = self._repository.list(
            entity_type=entity_type,
            entity_id=entity_id,
            actor=actor,
            action=action,
            source=source,
            before_id=before_id,
            limit=limit + 1,
        )
        items = rows[:limit]
        next_cursor = items[-1].id if len(rows) > limit and items else None
        return AuditPage(items=items, next_cursor=next_cursor)

    def get(self, log_id: int) -> AuditLog:
        row = self._repository.get(log_id)
        if row is None:
            raise NotFoundError("Audit log entry not found.")
        return row
