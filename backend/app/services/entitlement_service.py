"""Entitlements: what a customer may use, resolved from recorded rows.

The plan is the template (`plan_features`); a customer's effective
entitlements are derived from their own subscriptions every time they are
read. There is no second copy to drift: pausing or cancelling a
subscription is visible immediately, and a plan change takes effect with
the same transaction that changes the subscription.

Rules:
- Only `trialing`, `active` and `past_due` subscriptions grant access.
  Past-due customers keep service until the dunning ladder suspends them
  (DECISIONS-039/056); paused/cancelled/expired subscriptions do not.
- The same feature granted by several subscriptions resolves to the
  largest limit; `None` (unlimited) wins over any number. Every source is
  reported, so the answer is auditable.
- Absence of a row means "not granted". The service never invents a
  default entitlement.

Enforcement (Phase 75) is deliberately opt-in per surface: a plan that never
declares a feature leaves that surface uncapped, because customers predate the
feature table and a missing row must not cut them off. Once a plan declares the
feature, :meth:`EntitlementService.enforce_limit` applies the resolved limit;
``None`` means unlimited and a downgrade never deletes existing resources.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.models.catalog import Plan, PlanFeature
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.schemas.entitlements import (
    EntitlementOut,
    EntitlementSourceOut,
    EntitlementsOut,
    PlanFeatureIn,
)

GRANTING_STATUSES = (
    SubscriptionStatus.trialing,
    SubscriptionStatus.active,
    SubscriptionStatus.past_due,
)


@dataclass
class _Grant:
    """Aggregation bucket for one feature key across subscriptions."""

    unlimited: bool = False
    limit: int = 0
    sources: list[EntitlementSourceOut] = field(default_factory=list)


class EntitlementService:
    def __init__(self, session: Session) -> None:
        self._session = session

    # -- Plan templates ---------------------------------------------------

    def list_plan_features(self, plan_id: uuid.UUID) -> list[PlanFeature]:
        self._get_plan(plan_id)
        return list(
            self._session.scalars(
                select(PlanFeature)
                .where(PlanFeature.plan_id == plan_id)
                .order_by(PlanFeature.feature_key)
            )
        )

    def replace_plan_features(
        self, plan_id: uuid.UUID, features: list[PlanFeatureIn]
    ) -> list[PlanFeature]:
        """Replace the plan's feature set atomically.

        Replace (not patch) is deliberate: removing a feature is a
        first-class operation, and a replace cannot leave a half-edited
        template after a failed request.
        """
        self._get_plan(plan_id)
        keys = [feature.feature_key for feature in features]
        if len(keys) != len(set(keys)):
            raise ValidationError(
                "Feature keys must be unique within a plan.",
                details={"field": "features"},
            )
        self._session.execute(delete(PlanFeature).where(PlanFeature.plan_id == plan_id))
        for feature in features:
            self._session.add(
                PlanFeature(
                    plan_id=plan_id,
                    feature_key=feature.feature_key,
                    limit_value=feature.limit_value,
                    description=feature.description,
                )
            )
        self._session.flush()
        return self.list_plan_features(plan_id)

    # -- Resolution -------------------------------------------------------

    def resolve(self, customer_id: uuid.UUID) -> EntitlementsOut:
        customer = self._session.get(User, customer_id)
        if customer is None:
            raise NotFoundError("Customer not found.")
        if customer.role != UserRole.customer:
            raise ValidationError(
                "Entitlements apply to customer accounts only.",
                details={"field": "customer_id"},
            )

        rows = self._session.execute(
            select(
                PlanFeature.feature_key,
                PlanFeature.limit_value,
                Subscription.id,
                Subscription.plan_id,
                Subscription.status,
            )
            .join(Subscription, Subscription.plan_id == PlanFeature.plan_id)
            .where(
                Subscription.customer_id == customer_id,
                Subscription.status.in_(GRANTING_STATUSES),
            )
        ).all()

        granted: dict[str, _Grant] = {}
        for feature_key, limit_value, subscription_id, plan_id, status in rows:
            entry = granted.setdefault(feature_key, _Grant())
            entry.sources.append(
                EntitlementSourceOut(
                    subscription_id=subscription_id,
                    plan_id=plan_id,
                    status=status.value,
                )
            )
            if limit_value is None:
                entry.unlimited = True
            elif not entry.unlimited:
                entry.limit = max(entry.limit, limit_value)

        entitlements = []
        for feature_key in sorted(granted):
            entry = granted[feature_key]
            entitlements.append(
                EntitlementOut(
                    feature_key=feature_key,
                    limit_value=None if entry.unlimited else entry.limit,
                    unlimited=entry.unlimited,
                    sources=sorted(
                        entry.sources,
                        key=lambda source: (str(source.plan_id), str(source.subscription_id)),
                    ),
                )
            )

        return EntitlementsOut(
            customer_id=customer_id,
            entitlements=entitlements,
            generated_at=utcnow(),
        )

    # -- Enforcement ------------------------------------------------------

    def enforce_limit(
        self,
        customer_id: uuid.UUID,
        feature_key: str,
        *,
        current: int,
        requested: int = 1,
    ) -> int | None:
        """Apply a declared feature limit to a customer surface.

        Returns the effective limit (``None`` for unlimited) and raises
        :class:`ConflictError` when ``current + requested`` exceeds it. When no
        granting subscription declares ``feature_key`` the surface stays
        uncapped: that is the backward-compatible policy for customers whose
        plans predate the feature table, and it is stated openly rather than
        pretending the feature is universally enforced.
        """
        limits = self._session.scalars(
            select(PlanFeature.limit_value)
            .join(Subscription, Subscription.plan_id == PlanFeature.plan_id)
            .where(
                Subscription.customer_id == customer_id,
                Subscription.status.in_(GRANTING_STATUSES),
                PlanFeature.feature_key == feature_key,
            )
        ).all()
        if not limits:
            return None
        if any(value is None for value in limits):
            return None
        limit = max(value for value in limits if value is not None)
        if current + requested > limit:
            raise ConflictError(
                f"The current plan allows at most {limit} "
                f"{feature_key} resource(s).",
                details={
                    "feature_key": feature_key,
                    "limit": limit,
                    "current": current,
                },
            )
        return limit

    # -- Internals --------------------------------------------------------

    def _get_plan(self, plan_id: uuid.UUID) -> Plan:
        plan = self._session.get(Plan, plan_id)
        if plan is None:
            raise NotFoundError("Plan not found.")
        return plan
