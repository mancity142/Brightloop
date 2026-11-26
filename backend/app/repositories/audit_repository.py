"""Read access to the append-only audit log."""

from __future__ import annotations

import uuid

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.audit import AuditLog


class AuditRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list(
        self,
        *,
        entity_type: str | None,
        entity_id: str | None,
        actor: str | None,
        action: str | None,
        source: str | None,
        before_id: int | None,
        limit: int,
    ) -> list[AuditLog]:
        stmt = select(AuditLog).order_by(AuditLog.id.desc())
        if entity_type is not None:
            stmt = stmt.where(AuditLog.entity_type == entity_type)
        if entity_id is not None:
            stmt = stmt.where(AuditLog.entity_id == entity_id)
        if actor is not None:
            # ``actor`` accepts either the UUID or the role ("admin", "staff",
            # "customer", "webhook"...), which is what an operator actually
            # has in hand when investigating a change. Parsing the UUID keeps
            # the (actor_id, id) index usable; a role-only filter scans by role.
            try:
                actor_uuid = uuid.UUID(actor)
            except ValueError:
                stmt = stmt.where(AuditLog.actor_role == actor)
            else:
                stmt = stmt.where(
                    or_(
                        AuditLog.actor_id == actor_uuid,
                        AuditLog.actor_role == actor,
                    )
                )
        if action is not None:
            stmt = stmt.where(AuditLog.action == action)
        if source is not None:
            stmt = stmt.where(AuditLog.source == source)
        if before_id is not None:
            stmt = stmt.where(AuditLog.id < before_id)
        return list(self._session.scalars(stmt.limit(limit)))

    def get(self, log_id: int) -> AuditLog | None:
        return self._session.get(AuditLog, log_id)
