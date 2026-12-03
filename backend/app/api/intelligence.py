"""Billing Intelligence routes: anomalies, forecast and read-only copilot.

Staff and admins share access, like the analytics snapshot. The copilot is
strictly read-only by construction (see ``copilot_service``); these routes add
no mutation surface of their own.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.models.user import UserRole
from app.schemas.intelligence import (
    AnomalyReportOut,
    CopilotAnswerOut,
    CopilotQuestionIn,
    ForecastBacktestOut,
    ForecastReportOut,
)
from app.services.anomaly_service import AnomalyService
from app.services.copilot_service import CopilotService
from app.services.forecast_backtest import ForecastBacktestService
from app.services.forecast_service import ForecastService

router = APIRouter(prefix="/admin", tags=["intelligence"])

_STAFF = require_roles(UserRole.admin, UserRole.staff)


@router.get("/anomalies", response_model=AnomalyReportOut)
def list_anomalies(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_STAFF)],
) -> dict[str, Any]:
    """Detected invoice spikes, duplicate charges and refund anomalies."""
    return AnomalyService(session).detect()


@router.get("/forecast", response_model=ForecastReportOut)
def revenue_forecast(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_STAFF)],
) -> dict[str, Any]:
    """30/60/90-day MRR projection and expected dunning recovery."""
    return ForecastService(session).forecast()


@router.get("/forecast/backtest", response_model=ForecastBacktestOut)
def forecast_backtest(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_STAFF)],
    train_days: Annotated[int, Query(ge=1, le=365)] = 90,
    test_days: Annotated[int, Query(ge=1, le=180)] = 30,
) -> dict[str, Any]:
    """Score the empirical dunning-recovery rate on a later window.

    Withheld below the sample guards; see ``services/forecast_backtest.py``.
    """
    return ForecastBacktestService(session).run(
        train_days=train_days, test_days=test_days
    )


@router.post("/copilot/ask", response_model=CopilotAnswerOut)
def ask_copilot(
    payload: CopilotQuestionIn,
    _actor: Annotated[object, Depends(_STAFF)],
) -> dict[str, Any]:
    """Answer a billing question by calling read-only tools.

    Authentication is enforced before the copilot runs; the copilot then
    opens its own Postgres READ ONLY session for the tool calls.
    """
    return CopilotService().ask(payload.question)
