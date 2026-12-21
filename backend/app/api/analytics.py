"""Admin analytics routes (staff + admin)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.models.user import UserRole
from app.services.analytics_service import AnalyticsService

router = APIRouter(prefix="/admin/analytics", tags=["analytics"])


@router.get("")
def analytics_snapshot(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(require_roles(UserRole.admin, UserRole.staff))],
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
) -> dict[str, object]:
    return AnalyticsService(session).snapshot(
        start_date=start_date, end_date=end_date, currency=currency
    )


@router.get("/mrr-movement")
def mrr_movement(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(require_roles(UserRole.admin, UserRole.staff))],
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
) -> dict[str, object]:
    """MRR waterfall, ARR, NRR and logo/revenue churn for a window."""
    return AnalyticsService(session).mrr_movement(
        start_date=start_date, end_date=end_date, currency=currency
    )


@router.get("/cohorts")
def cohorts(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(require_roles(UserRole.admin, UserRole.staff))],
    months: Annotated[int, Query(ge=1, le=24)] = 12,
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
) -> dict[str, object]:
    """Sign-up cohort logo and revenue retention matrix."""
    return AnalyticsService(session).cohort_retention(
        months=months, currency=currency
    )


@router.get("/revenue-recognition")
def revenue_recognition(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(require_roles(UserRole.admin, UserRole.staff))],
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
) -> dict[str, object]:
    """Cash collected vs revenue recognized vs deferred balance."""
    return AnalyticsService(session).revenue_recognition(
        start_date=start_date, end_date=end_date, currency=currency
    )


@router.get("/revenue-recognition.csv")
def revenue_recognition_csv(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(require_roles(UserRole.admin, UserRole.staff))],
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
) -> Response:
    """CSV export of the revenue recognition report."""
    content = AnalyticsService(session).revenue_recognition_csv(
        start_date=start_date, end_date=end_date, currency=currency
    )
    return Response(
        content=content,
        media_type="text/csv",
        headers={
            "Content-Disposition": (
                'attachment; filename="revenue-recognition.csv"'
            ),
            "Cache-Control": "private, max-age=0, must-revalidate",
        },
    )


@router.get("/margins")
def margins(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(require_roles(UserRole.admin, UserRole.staff))],
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
) -> dict[str, object]:
    """Gross margin on the recurring subscription book, per product."""
    return AnalyticsService(session).margins(currency=currency)


@router.get("/ar-aging")
def ar_aging(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(require_roles(UserRole.admin, UserRole.staff))],
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
) -> dict[str, object]:
    """Accounts-receivable ageing buckets per currency."""
    return AnalyticsService(session).ar_aging(currency=currency)


@router.get("/overdue")
def overdue_worklist(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(require_roles(UserRole.admin, UserRole.staff))],
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
) -> list[dict[str, object]]:
    """Open, past-due invoices, oldest first."""
    return AnalyticsService(session).overdue_worklist(currency=currency)


@router.get("/overdue.csv")
def overdue_csv(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(require_roles(UserRole.admin, UserRole.staff))],
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
) -> Response:
    """CSV export of the overdue worklist."""
    content = AnalyticsService(session).overdue_csv(currency=currency)
    return Response(
        content=content,
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="overdue-invoices.csv"',
            "Cache-Control": "private, max-age=0, must-revalidate",
        },
    )
