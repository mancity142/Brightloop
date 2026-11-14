"""Health and readiness endpoints (used by Docker, CI and load balancers)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.core.metrics import render_prometheus
from app.core.version import APP_VERSION
from app.models.user import UserRole

router = APIRouter(tags=["health"])


@router.get("/health", summary="Liveness probe")
def health() -> dict:
    return {"status": "ok", "version": APP_VERSION}


@router.get("/ready", summary="Readiness probe (checks DB connectivity)")
def ready(db: Session = Depends(get_db)) -> dict:
    db.execute(text("SELECT 1"))
    return {"status": "ready", "version": APP_VERSION}


@router.get(
    "/metrics",
    summary="Prometheus metrics (staff/admin; scrape with an authenticated job)",
    response_class=Response,
)
def metrics(
    _actor: object = Depends(require_roles(UserRole.admin, UserRole.staff)),
) -> Response:
    return Response(
        content=render_prometheus(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
