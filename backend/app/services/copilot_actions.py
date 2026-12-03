"""Copilot action proposals: validate, propose, confirm, cancel (Phase 67).

The copilot itself stays read-only. This service is the explicit, human-gated
mutation path:

- ``propose`` validates a whitelisted action and its typed arguments against
  the current object, then stores an inert proposal with a short TTL. It never
  changes the object.
- ``confirm`` locks the proposal row, re-checks that it is still proposed and
  unexpired, and only then calls the existing service method with the
  confirming actor, so every existing permission, state-machine and audit rule
  still applies.
- ``cancel`` closes a proposal without touching the object.

A proposal whose TTL elapsed is reported as ``expired`` by
:func:`effective_status` without being rewritten, so the stored history stays
intact.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.errors import (
    ConflictError,
    NotFoundError,
    UnprocessableError,
    ValidationError,
)
from app.core.metrics import increment_counter
from app.core.state_machine import assert_subscription_transition
from app.models.copilot_actions import (
    CopilotActionKind,
    CopilotActionProposal,
    CopilotActionStatus,
)
from app.models.subscriptions import SubscriptionStatus
from app.models.user import User
from app.services.subscription_service import SubscriptionService

PROPOSAL_TTL_MINUTES = 15
MIN_PROPOSAL_TTL_MINUTES = 1
MAX_PROPOSAL_TTL_MINUTES = 60


class SubscriptionActionArgs(BaseModel):
    subscription_id: uuid.UUID


class PauseSubscriptionArgs(SubscriptionActionArgs):
    pass


class ResumeSubscriptionArgs(SubscriptionActionArgs):
    pass


@dataclass(frozen=True)
class ActionSpec:
    kind: CopilotActionKind
    label: str
    target_status: SubscriptionStatus
    args_model: type[SubscriptionActionArgs]


ACTION_SPECS: dict[CopilotActionKind, ActionSpec] = {
    CopilotActionKind.pause_subscription: ActionSpec(
        kind=CopilotActionKind.pause_subscription,
        label="Pause subscription",
        target_status=SubscriptionStatus.paused,
        args_model=PauseSubscriptionArgs,
    ),
    CopilotActionKind.resume_subscription: ActionSpec(
        kind=CopilotActionKind.resume_subscription,
        label="Resume subscription",
        target_status=SubscriptionStatus.active,
        args_model=ResumeSubscriptionArgs,
    ),
}

# Human-facing names for the effective (derived) status are the values
# themselves; ``expired`` is derived and never stored.

def effective_status(row: CopilotActionProposal, *, now: datetime) -> str:
    """The status a human should see, without editing the stored row.

    An unconfirmed proposal past its TTL is ``expired``. Nothing is written:
    the row still says ``proposed`` with the original timestamps, so the
    history is not rewritten by a cleanup path.
    """
    if row.status == CopilotActionStatus.proposed and row.expires_at <= now:
        return "expired"
    return row.status.value


def _parse_action(raw: str) -> CopilotActionKind:
    try:
        return CopilotActionKind(raw)
    except ValueError:
        allowed = ", ".join(kind.value for kind in CopilotActionKind)
        raise UnprocessableError(
            f"Unknown copilot action; allowed actions are: {allowed}.",
            details={"field": "action"},
        ) from None


def _parse_args(
    spec: ActionSpec, arguments: dict[str, Any]
) -> SubscriptionActionArgs:
    try:
        return spec.args_model.model_validate(arguments)
    except PydanticValidationError as exc:
        raise UnprocessableError(
            f"Invalid arguments for {spec.kind.value}.",
            details={"field": "arguments", "errors": exc.errors()},
        ) from None


def _summary(
    *,
    spec: ActionSpec,
    subscription_id: uuid.UUID,
    customer_email: str,
    plan_name: str,
    current_status: SubscriptionStatus,
    resume_starts_new_period: bool,
) -> str:
    base = (
        f"{spec.label} {subscription_id} for {customer_email} ({plan_name}); "
        f"{current_status.value} -> {spec.target_status.value}."
    )
    if spec.kind == CopilotActionKind.pause_subscription:
        return base + " Service stops immediately; it can be resumed later."
    if resume_starts_new_period:
        return base + (
            " The paid period has ended, so resuming starts a new period and "
            "issues an invoice now."
        )
    return base + " The paid period still has time left; no invoice is issued."


class CopilotActionService:
    def __init__(self, session: Session, *, now: datetime | None = None) -> None:
        self._session = session
        self._now = now or utcnow()

    def propose(
        self,
        *,
        actor: User,
        action: str,
        arguments: dict[str, Any],
        ttl_minutes: int = PROPOSAL_TTL_MINUTES,
    ) -> CopilotActionProposal:
        if not MIN_PROPOSAL_TTL_MINUTES <= ttl_minutes <= MAX_PROPOSAL_TTL_MINUTES:
            raise ValidationError(
                f"ttl_minutes must be between {MIN_PROPOSAL_TTL_MINUTES} and "
                f"{MAX_PROPOSAL_TTL_MINUTES}.",
                details={"field": "ttl_minutes"},
            )
        kind = _parse_action(action)
        spec = ACTION_SPECS[kind]
        args = _parse_args(spec, arguments)
        subscription_id = args.subscription_id

        subscriptions = SubscriptionService(self._session)
        subscription = subscriptions.get_subscription(subscription_id, actor=actor)
        # Fail early with the same rule the commit will enforce. The state may
        # still change before confirmation, so confirm re-checks by executing.
        assert_subscription_transition(subscription.status, spec.target_status)

        customer = self._session.get(User, subscription.customer_id)
        plan = subscriptions.catalog.get_plan(subscription.plan_id)
        customer_email = customer.email if customer is not None else "unknown"
        plan_name = plan.name if plan is not None else "unknown plan"
        stale = (
            subscription.current_period_start is None
            or subscription.current_period_end is None
            or subscription.current_period_end <= self._now
        )
        row = CopilotActionProposal(
            action=kind,
            arguments=args.model_dump(mode="json"),
            summary=_summary(
                spec=spec,
                subscription_id=subscription.id,
                customer_email=customer_email,
                plan_name=plan_name,
                current_status=subscription.status,
                resume_starts_new_period=stale,
            ),
            status=CopilotActionStatus.proposed,
            proposed_by_id=actor.id,
            expires_at=self._now + timedelta(minutes=ttl_minutes),
        )
        self._session.add(row)
        self._session.flush()
        increment_counter(
            "bl_copilot_action_proposals_total",
            doc="Copilot action proposals created, by action.",
            action=kind.value,
        )
        return row

    def list_proposals(
        self, *, limit: int = 50
    ) -> list[CopilotActionProposal]:
        return list(
            self._session.scalars(
                select(CopilotActionProposal)
                .order_by(
                    CopilotActionProposal.proposed_at.desc(),
                    CopilotActionProposal.id.desc(),
                )
                .limit(limit)
            ).all()
        )

    def get_proposal(
        self, proposal_id: uuid.UUID, *, for_update: bool = False
    ) -> CopilotActionProposal:
        statement = select(CopilotActionProposal).where(
            CopilotActionProposal.id == proposal_id
        )
        if for_update:
            statement = statement.with_for_update()
        row = self._session.scalars(statement).one_or_none()
        if row is None:
            raise NotFoundError("Copilot action proposal not found.")
        return row

    def confirm(
        self, proposal_id: uuid.UUID, *, actor: User
    ) -> CopilotActionProposal:
        row = self.get_proposal(proposal_id, for_update=True)
        self._assert_pending(row)
        spec = ACTION_SPECS[row.action]
        args = _parse_args(spec, row.arguments)
        subscription_id = args.subscription_id

        subscriptions = SubscriptionService(self._session)
        before = subscriptions.get_subscription(subscription_id, actor=actor)
        previous_status = before.status.value
        if spec.kind == CopilotActionKind.pause_subscription:
            subscription = subscriptions.pause(subscription_id, actor=actor)
        else:
            subscription = subscriptions.resume(subscription_id, actor=actor)

        row.status = CopilotActionStatus.confirmed
        row.decided_by_id = actor.id
        row.decided_at = self._now
        row.result = {
            "subscription_id": str(subscription.id),
            "customer_id": str(subscription.customer_id),
            "previous_status": previous_status,
            "status": subscription.status.value,
        }
        increment_counter(
            "bl_copilot_action_decisions_total",
            doc="Copilot action decisions (confirmed or cancelled), by action.",
            action=row.action.value,
            decision="confirmed",
        )
        return row

    def cancel(
        self, proposal_id: uuid.UUID, *, actor: User
    ) -> CopilotActionProposal:
        row = self.get_proposal(proposal_id, for_update=True)
        self._assert_pending(row)
        row.status = CopilotActionStatus.cancelled
        row.decided_by_id = actor.id
        row.decided_at = self._now
        increment_counter(
            "bl_copilot_action_decisions_total",
            doc="Copilot action decisions (confirmed or cancelled), by action.",
            action=row.action.value,
            decision="cancelled",
        )
        return row

    def _assert_pending(self, row: CopilotActionProposal) -> None:
        if row.status != CopilotActionStatus.proposed:
            raise ConflictError(
                f"This proposal is already {row.status.value}; it cannot be changed."
            )
        if row.expires_at <= self._now:
            raise ConflictError(
                "This proposal has expired; propose the action again."
            )


__all__ = [
    "ACTION_SPECS",
    "MAX_PROPOSAL_TTL_MINUTES",
    "MIN_PROPOSAL_TTL_MINUTES",
    "PROPOSAL_TTL_MINUTES",
    "CopilotActionService",
    "effective_status",
]
