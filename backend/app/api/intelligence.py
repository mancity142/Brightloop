"""Billing Intelligence routes: anomalies, forecast and read-only copilot.

Staff and admins share access, like the analytics snapshot. The copilot is
strictly read-only by construction (see ``copilot_service``); these routes add
no mutation surface of their own.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.clock import utcnow
from app.core.db import get_db
from app.models.copilot_actions import CopilotActionProposal
from app.models.user import User, UserRole
from app.schemas.intelligence import (
    AnomalyReportOut,
    CopilotActionProposalOut,
    CopilotActionProposeIn,
    CopilotAnswerOut,
    CopilotQuestionIn,
    ForecastBacktestOut,
    ForecastReportOut,
)
from app.services.anomaly_service import AnomalyService
from app.services.copilot_actions import CopilotActionService, effective_status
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


def _proposal_out(
    session: Session, row: CopilotActionProposal
) -> CopilotActionProposalOut:
    proposer = session.get(User, row.proposed_by_id)
    decider = (
        session.get(User, row.decided_by_id)
        if row.decided_by_id is not None
        else None
    )
    return CopilotActionProposalOut(
        id=row.id,
        action=row.action.value,
        arguments=row.arguments,
        summary=row.summary,
        status=effective_status(row, now=utcnow()),
        proposed_by_id=row.proposed_by_id,
        proposed_by_email=proposer.email if proposer is not None else None,
        proposed_at=row.proposed_at,
        expires_at=row.expires_at,
        decided_by_id=row.decided_by_id,
        decided_by_email=decider.email if decider is not None else None,
        decided_at=row.decided_at,
        result=row.result,
    )


@router.post(
    "/copilot/actions/propose",
    response_model=CopilotActionProposalOut,
    status_code=status.HTTP_201_CREATED,
)
def propose_copilot_action(
    payload: CopilotActionProposeIn,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(_STAFF)],
) -> CopilotActionProposalOut:
    """Prepare a whitelisted action. Nothing is executed until confirmation."""
    row = CopilotActionService(session).propose(
        actor=actor,
        action=payload.action,
        arguments=payload.arguments,
        ttl_minutes=payload.ttl_minutes,
    )
    return _proposal_out(session, row)


@router.get(
    "/copilot/actions", response_model=list[CopilotActionProposalOut]
)
def list_copilot_actions(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(_STAFF)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[CopilotActionProposalOut]:
    """Proposals newest first, including confirmed, cancelled and expired."""
    rows = CopilotActionService(session).list_proposals(limit=limit)
    return [_proposal_out(session, row) for row in rows]


@router.post(
    "/copilot/actions/{proposal_id}/confirm",
    response_model=CopilotActionProposalOut,
)
def confirm_copilot_action(
    proposal_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(_STAFF)],
) -> CopilotActionProposalOut:
    """Execute a proposal exactly once, with the confirming actor's rights."""
    row = CopilotActionService(session).confirm(proposal_id, actor=actor)
    return _proposal_out(session, row)


@router.post(
    "/copilot/actions/{proposal_id}/cancel",
    response_model=CopilotActionProposalOut,
)
def cancel_copilot_action(
    proposal_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(_STAFF)],
) -> CopilotActionProposalOut:
    """Close a proposal without touching the underlying object."""
    row = CopilotActionService(session).cancel(proposal_id, actor=actor)
    return _proposal_out(session, row)
