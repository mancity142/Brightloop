"""Subscription routes: create (staff), list/get, cancel/pause/resume."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.db import get_db
from app.core.pagination import encode_cursor
from app.models.cancellation import CancellationFeedback
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.schemas.billing import (
    CancelRequest,
    PlanChangeHistoryOut,
    PlanChangeOut,
    PlanChangePreviewOut,
    PlanChangeRequest,
    SubscriptionCreate,
    SubscriptionOut,
    SubscriptionUpdate,
)
from app.schemas.cancellation import (
    CancellationFeedbackCreate,
    CancellationFeedbackOut,
)
from app.services.cancellation import CancellationService
from app.services.plan_changes import list_plan_changes
from app.services.subscription_service import SubscriptionService

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])

_write_staff = Depends(require_roles(UserRole.admin, UserRole.staff))


@router.post("", status_code=status.HTTP_201_CREATED, response_model=SubscriptionOut)
def create_subscription(
    payload: SubscriptionCreate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_staff],
) -> Subscription:
    return SubscriptionService(session).create_direct(
        actor=actor,
        customer_id=payload.customer_id,
        plan_id=payload.plan_id,
        price_id=payload.price_id,
        tax_rate_id=payload.tax_rate_id,
        discount_id=payload.discount_id,
        quantity=payload.quantity,
        variant_id=payload.variant_id,
        payment_terms_days=payload.payment_terms_days,
        ends_at=payload.ends_at,
    )


@router.get("", response_model=list[SubscriptionOut])
def list_subscriptions(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
    customer_id: uuid.UUID | None = None,
    subscription_status: Annotated[SubscriptionStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    cursor: str | None = None,
) -> list[Subscription]:
    rows = SubscriptionService(session).list_subscriptions(
        actor=actor,
        customer_id=customer_id,
        status=subscription_status,
        limit=limit,
        offset=offset,
        cursor=cursor,
    )
    if len(rows) == limit:
        response.headers["X-Next-Cursor"] = encode_cursor(
            rows[-1].created_at, rows[-1].id
        )
    return rows


@router.get("/{subscription_id}", response_model=SubscriptionOut)
def get_subscription(
    subscription_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Subscription:
    return SubscriptionService(session).get_subscription(subscription_id, actor=actor)


@router.get(
    "/{subscription_id}/plan-changes",
    response_model=list[PlanChangeHistoryOut],
)
def list_subscription_plan_changes(
    subscription_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> list:
    """Committed plan changes for one subscription, oldest first."""
    service = SubscriptionService(session)
    service.get_subscription(subscription_id, actor=actor)
    return list_plan_changes(session, subscription_id)


@router.patch("/{subscription_id}", response_model=SubscriptionOut)
def update_subscription(
    subscription_id: uuid.UUID,
    payload: SubscriptionUpdate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Subscription:
    return SubscriptionService(session).change_quantity(
        subscription_id, actor=actor, quantity=payload.quantity
    )


@router.post("/{subscription_id}/plan-change/preview", response_model=PlanChangePreviewOut)
def preview_plan_change(
    subscription_id: uuid.UUID,
    payload: PlanChangeRequest,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> PlanChangePreviewOut:
    """What a plan change would charge today, and the next invoice."""
    return SubscriptionService(session).preview_plan_change(
        subscription_id,
        actor=actor,
        plan_id=payload.plan_id,
        price_id=payload.price_id,
        quantity=payload.quantity,
    )


@router.post("/{subscription_id}/plan-change", response_model=PlanChangeOut)
def change_plan(
    subscription_id: uuid.UUID,
    payload: PlanChangeRequest,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> PlanChangeOut:
    """Apply a plan change immediately; invoice only the positive
    prorated difference (unused time is never refunded, DECISIONS-051).
    Customers may change their own subscription (self-service)."""
    subscription, invoice, preview = SubscriptionService(session).change_plan(
        subscription_id,
        actor=actor,
        plan_id=payload.plan_id,
        price_id=payload.price_id,
        quantity=payload.quantity,
    )
    return PlanChangeOut(subscription=subscription, invoice=invoice, preview=preview)


@router.post("/{subscription_id}/undo-cancel", response_model=SubscriptionOut)
def undo_cancel_subscription(
    subscription_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_staff],
) -> Subscription:
    """Undo a scheduled end-of-period cancellation before it takes effect."""
    return SubscriptionService(session).undo_cancel(subscription_id, actor=actor)


@router.post("/{subscription_id}/cancel", response_model=SubscriptionOut)
def cancel_subscription(
    subscription_id: uuid.UUID,
    payload: CancelRequest,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> Subscription:
    return SubscriptionService(session).cancel(
        subscription_id,
        actor=actor,
        reason=payload.reason,
        at_period_end=payload.at_period_end,
    )


@router.post(
    "/{subscription_id}/cancellation",
    status_code=status.HTTP_201_CREATED,
    response_model=CancellationFeedbackOut,
)
def cancelled_with_feedback(
    subscription_id: uuid.UUID,
    payload: CancellationFeedbackCreate,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
) -> object:
    """Self-serve cancellation: record the reason, then save or schedule.

    ``accept_save_action`` accepts the deployment's configured offer (pause
    until period end, or a retention discount) and leaves the subscription
    live. Otherwise cancellation is scheduled for the end of the paid period.
    """
    return CancellationService(session).record_decision(
        subscription_id,
        actor=actor,
        reason=payload.reason,
        feedback=payload.feedback,
        accept_save_action=payload.accept_save_action,
    )


@router.get(
    "/{subscription_id}/cancellation-feedback",
    response_model=list[CancellationFeedbackOut],
)
def list_cancellation_feedback(
    subscription_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[CancellationFeedback]:
    return CancellationService(session).list_feedback(
        actor=actor,
        subscription_id=subscription_id,
        limit=limit,
        offset=offset,
    )


@router.post("/{subscription_id}/pause", response_model=SubscriptionOut)
def pause_subscription(
    subscription_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_staff],
) -> Subscription:
    return SubscriptionService(session).pause(subscription_id, actor=actor)


@router.post("/{subscription_id}/resume", response_model=SubscriptionOut)
def resume_subscription(
    subscription_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, _write_staff],
) -> Subscription:
    return SubscriptionService(session).resume(subscription_id, actor=actor)
