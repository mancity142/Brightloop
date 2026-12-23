"""Churn risk routes (Phase 64).

Staff and admins can read risk; only admins can persist a snapshot. Reading
computes today's live score from committed rows, so the page is useful before
the first worker run; the snapshot endpoint and the worker fill the history
that a later model will train on.

There is deliberately no route that changes a customer's plan, sends a
retention offer, or applies a discount. Risk is advice to a human, not an
automation trigger.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.db import get_db
from app.core.errors import NotFoundError
from app.models.churn import ChurnTier
from app.models.churn_evaluation import ChurnPromotionDecision
from app.models.user import User, UserRole
from app.schemas.churn import (
    ChurnEvaluationOut,
    ChurnEvaluationRunDetailOut,
    ChurnEvaluationRunOut,
    ChurnModelArtifactOut,
    ChurnModelDeactivationOut,
    ChurnModelStatusOut,
    ChurnPromotionReviewIn,
    ChurnRiskReportOut,
    ChurnSnapshotOut,
    CustomerChurnRiskOut,
)
from app.services.churn_evaluation import ChurnEvaluationService
from app.services.churn_evaluation_runs import ChurnEvaluationRunService
from app.services.churn_model import ChurnModelService
from app.services.churn_service import ChurnService

router = APIRouter(prefix="/admin", tags=["churn"])

_STAFF = require_roles(UserRole.admin, UserRole.staff)
_ADMIN = require_roles(UserRole.admin)


@router.get("/churn-risk", response_model=ChurnRiskReportOut)
def list_churn_risk(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_STAFF)],
    tier: ChurnTier | None = None,
    min_score: int = Query(default=0, ge=0, le=100),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, object]:
    """Current risk for every customer with a live subscription.

    ``counts`` always describes the whole scored population; the ``risks``
    list is what the filters narrowed. A page that says "3 critical" must not
    change when the viewer filters to one tier.
    """
    service = ChurnService(session)
    risks = service.score_all()
    counts = service.tier_counts(risks)
    filtered = [
        risk
        for risk in risks
        if (tier is None or risk.tier is tier) and risk.score >= min_score
    ][:limit]
    return {
        "as_of": service.as_of,
        "scored_customers": len(risks),
        "counts": counts,
        "risks": [risk.as_dict() for risk in filtered],
    }


@router.get("/churn-risk/evaluation", response_model=ChurnEvaluationOut)
def churn_evaluation(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_STAFF)],
    train_days: int = Query(default=90, ge=1, le=365),
    test_days: int = Query(default=30, ge=1, le=180),
    horizon_days: int = Query(default=30, ge=1, le=180),
) -> dict[str, object]:
    """Compare a snapshot-trained model with the Phase 64 rule on a time split.

    Read-only and never served: the model is fitted in-process for this report
    only. Scores are withheld below the sample and class-balance guards; see
    ``services/churn_evaluation.py``.
    """
    return ChurnEvaluationService(session).run(
        train_days=train_days, test_days=test_days, horizon_days=horizon_days
    )


@router.post(
    "/churn-risk/evaluation/runs",
    response_model=ChurnEvaluationRunDetailOut,
    status_code=status.HTTP_201_CREATED,
)
def persist_churn_evaluation_run(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(_STAFF)],
    train_days: int = Query(default=90, ge=1, le=365),
    test_days: int = Query(default=30, ge=1, le=180),
    horizon_days: int = Query(default=30, ge=1, le=180),
) -> dict[str, object]:
    """Evaluate now and store the immutable report for later review.

    Persisting does not change what is served. The stored ``served`` flag is
    copied from the report (always false today); a review is a recorded
    recommendation, not a deployment.
    """
    report = ChurnEvaluationService(session).run(
        train_days=train_days, test_days=test_days, horizon_days=horizon_days
    )
    run = ChurnEvaluationRunService(session).persist(report, actor=actor)
    return ChurnEvaluationRunService(session).describe_run(run)


@router.get(
    "/churn-risk/evaluation/runs", response_model=list[ChurnEvaluationRunOut]
)
def list_churn_evaluation_runs(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(_STAFF)],
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict[str, object]]:
    """Past runs newest first, each with its review (if any)."""
    service = ChurnEvaluationRunService(session)
    return service.describe_runs(service.list_runs(limit=limit))


@router.get(
    "/churn-risk/evaluation/runs/{run_id}",
    response_model=ChurnEvaluationRunDetailOut,
)
def get_churn_evaluation_run(
    run_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[User, Depends(_STAFF)],
) -> dict[str, object]:
    """One stored run including the full report it captured."""
    service = ChurnEvaluationRunService(session)
    return service.describe_run(service.get_run(run_id))


@router.post(
    "/churn-risk/evaluation/runs/{run_id}/review",
    response_model=ChurnEvaluationRunDetailOut,
)
def review_churn_evaluation_run(
    run_id: uuid.UUID,
    payload: ChurnPromotionReviewIn,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(_ADMIN)],
) -> dict[str, object]:
    """Record one initial decision on a run.

    ``promote`` is gated on a sufficient run whose model beat the rule;
    ``hold`` and ``reject`` are always allowed. A run gets one initial review;
    later corrections go through the amendments endpoint.
    """
    service = ChurnEvaluationRunService(session)
    service.review(
        run_id,
        decision=ChurnPromotionDecision(payload.decision),
        note=payload.note,
        actor=actor,
    )
    return service.describe_run(service.get_run(run_id))


@router.post(
    "/churn-risk/evaluation/runs/{run_id}/review/amendments",
    response_model=ChurnEvaluationRunDetailOut,
)
def amend_churn_evaluation_review(
    run_id: uuid.UUID,
    payload: ChurnPromotionReviewIn,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(_ADMIN)],
) -> dict[str, object]:
    """Append a correction to an existing review without editing history.

    The original decision stays in the record; the latest amendment is the
    effective decision. ``promote`` is still gated on the run's evidence.
    """
    service = ChurnEvaluationRunService(session)
    service.amend_review(
        run_id,
        decision=ChurnPromotionDecision(payload.decision),
        note=payload.note,
        actor=actor,
    )
    return service.describe_run(service.get_run(run_id))


@router.post(
    "/churn-risk/evaluation/runs/{run_id}/activate",
    response_model=ChurnModelArtifactOut,
)
def activate_churn_model(
    run_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(_ADMIN)],
) -> dict[str, object]:
    """Serve a promoted run's model as the active, versioned artifact.

    Activation is gated on the run's evidence *and* an effective ``promote``
    review. Any previously active artifact is deactivated in the same
    transaction. The rule score remains primary; the model probability is
    shown beside it and predictions start logging with the next snapshot.
    """
    service = ChurnModelService(session)
    artifact = service.activate(run_id, actor=actor)
    return service.describe(artifact)


@router.get("/churn-risk/model", response_model=ChurnModelStatusOut)
def churn_model_status(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_STAFF)],
    window_days: int = Query(default=30, ge=1, le=365),
) -> dict[str, object]:
    """Active model card plus live drift/calibration monitoring."""
    return ChurnModelService(session).status(window_days=window_days)


@router.get("/churn-risk/models", response_model=list[ChurnModelArtifactOut])
def list_churn_models(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_STAFF)],
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict[str, object]]:
    """Every artifact version newest first, active or not."""
    return ChurnModelService(session).list_artifacts(limit=limit)


@router.post(
    "/churn-risk/models/{artifact_id}/activate",
    response_model=ChurnModelArtifactOut,
)
def reactivate_churn_model(
    artifact_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(_ADMIN)],
) -> dict[str, object]:
    """Roll back to a previously created artifact (admin one-click rollback).

    The artifact's source run must still meet the promotion gate and carry an
    effective ``promote`` review. Any currently active artifact is
    deactivated in the same transaction and the change is audited.
    """
    service = ChurnModelService(session)
    artifact = service.reactivate(artifact_id, actor=actor)
    return service.describe(artifact)


@router.post("/churn-risk/model/deactivate", response_model=ChurnModelDeactivationOut)
def deactivate_churn_model(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(_ADMIN)],
) -> dict[str, object]:
    """Return scoring to the deterministic rule alone; history is kept."""
    artifact = ChurnModelService(session).deactivate(actor=actor)
    return {
        "deactivated": artifact is not None,
        "version": artifact.version if artifact is not None else None,
    }


@router.get(
    "/customers/{customer_id}/churn-risk", response_model=CustomerChurnRiskOut
)
def customer_churn_risk(
    customer_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_STAFF)],
) -> dict[str, object]:
    """One customer's current score plus the persisted daily history."""
    customer = session.get(User, customer_id)
    if customer is None or customer.role != UserRole.customer:
        raise NotFoundError("Customer not found.")
    service = ChurnService(session)
    current = service.risk_for_customer(customer_id)
    history = service.history(customer_id)
    return {
        "customer_id": customer.id,
        "customer_email": customer.email,
        "as_of": service.as_of,
        "current": current.as_dict() if current is not None else None,
        "history": [
            {
                "snapshot_date": row.snapshot_date,
                "score": row.score,
                "tier": row.tier.value,
                "factors": row.factors,
                "action": row.action,
            }
            for row in history
        ],
    }


@router.post("/churn-risk/snapshot", response_model=ChurnSnapshotOut)
def write_churn_snapshot(
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[object, Depends(_ADMIN)],
    force: bool = False,
) -> dict[str, object]:
    """Persist today's scores once; ``force`` refreshes the same day.

    The worker calls the same service every cycle; the idempotency check lives
    in the service, so a manual call cannot create a second row per customer
    per day unless an operator explicitly asks for a refresh.
    """
    result = ChurnService(session).snapshot(force=force)
    return {
        "as_of": result.as_of,
        "written": result.written,
        "skipped": result.skipped,
        "predictions_logged": result.predictions_logged,
    }
