"""Entitlement routes: plan templates (staff) and resolved access (self/self-service)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.db import get_db
from app.core.errors import ValidationError
from app.models.catalog import PlanFeature
from app.models.user import User, UserRole
from app.schemas.entitlements import (
    EntitlementsOut,
    PlanFeatureOut,
    PlanFeaturesReplace,
)
from app.services.entitlement_service import EntitlementService

router = APIRouter(tags=["entitlements"])

_write_admin = Depends(require_roles(UserRole.admin))
_read_staff = Depends(require_roles(UserRole.admin, UserRole.staff))


@router.get("/entitlements", response_model=EntitlementsOut)
def get_entitlements(
    session: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(get_current_user)],
    customer_id: uuid.UUID | None = None,
) -> EntitlementsOut:
    """What the caller (or, for staff, a named customer) is entitled to.

    Customers are always scoped to their own account; a ``customer_id``
    supplied by a customer is ignored rather than trusted. Staff must name
    the customer explicitly, so a staff account never receives a
    meaningless empty answer by accident.
    """
    if actor.role == UserRole.customer:
        target = actor.id
    else:
        if customer_id is None:
            raise ValidationError(
                "customer_id is required for staff.",
                details={"field": "customer_id"},
            )
        target = customer_id
    return EntitlementService(session).resolve(target)


@router.get("/plans/{plan_id}/features", response_model=list[PlanFeatureOut])
def list_plan_features(
    plan_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[PlanFeature, _read_staff],
) -> list[PlanFeature]:
    return EntitlementService(session).list_plan_features(plan_id)


@router.put("/plans/{plan_id}/features", response_model=list[PlanFeatureOut])
def replace_plan_features(
    plan_id: uuid.UUID,
    payload: PlanFeaturesReplace,
    session: Annotated[Session, Depends(get_db)],
    _actor: Annotated[PlanFeature, _write_admin],
) -> list[PlanFeature]:
    return EntitlementService(session).replace_plan_features(plan_id, payload.features)
