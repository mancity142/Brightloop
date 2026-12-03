"""Measure what happens after a decline (Phase 65).

Dunning used to be one fixed ladder for every failure. Persisting the decline
class makes it possible to ask the only question that matters: does the policy
actually recover money? This module answers that from committed rows, grouping
failed attempts by class and code.

Definitions, stated plainly because they matter:

- A **decline event** is a payment created in the window that either carries a
  recorded decline reason or is currently ``failed``. Legacy failures without
  a reason are counted as ``unknown`` rather than dropped.
- An event is **recovered** when the same invoice has a succeeded payment at
  least one second after the decline and within the recovery window. A payment
  that failed and later succeeded in place counts too - its decline fields are
  kept as history.
- Measurement is **event-level, not invoice-level**: two declines on the same
  invoice can both be followed by one success. The rate describes attempts,
  which is the decision the policy governs.
- The dunning split (attempted vs not) is **observational**. There is no
  control group: invoices that receive a reminder may differ systematically
  from those that do not. It is reported as a signal, never as lift.

Nothing here writes. The report is a read-only aggregate over payments,
refunds and dunning attempts.
"""

from __future__ import annotations

import statistics
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models.dunning import DunningAttempt
from app.models.payments import DeclineClass, Payment, PaymentStatus
from app.services.declines import POLICIES, POLICY_VERSION, RetryPolicy

CLASS_ORDER: tuple[str, ...] = (
    DeclineClass.soft.value,
    DeclineClass.hard.value,
    DeclineClass.no_retry.value,
    "unknown",
)


@dataclass(frozen=True)
class RecoveryStats:
    declines: int
    recovered: int
    recovery_rate: float
    median_days_to_recovery: float | None

    def as_dict(self) -> dict[str, object]:
        return {
            "declines": self.declines,
            "recovered": self.recovered,
            "recovery_rate": self.recovery_rate,
            "median_days_to_recovery": self.median_days_to_recovery,
        }


@dataclass(frozen=True)
class ClassRecovery:
    decline_class: str
    label: str
    retryable: bool
    next_retry_days: int | None
    recommended_action: str
    stats: RecoveryStats

    def as_dict(self) -> dict[str, object]:
        return {
            "decline_class": self.decline_class,
            "label": self.label,
            "retryable": self.retryable,
            "next_retry_days": self.next_retry_days,
            "recommended_action": self.recommended_action,
            **self.stats.as_dict(),
        }


@dataclass(frozen=True)
class CodeRecovery:
    code: str
    decline_class: str
    stats: RecoveryStats

    def as_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "decline_class": self.decline_class,
            **self.stats.as_dict(),
        }


@dataclass(frozen=True)
class RecoveryReport:
    as_of: datetime
    window_days: int
    recovery_window_days: int
    totals: RecoveryStats
    by_class: tuple[ClassRecovery, ...]
    by_code: tuple[CodeRecovery, ...]
    dunning_after_attempt: RecoveryStats
    dunning_no_attempt: RecoveryStats
    policies: tuple[RetryPolicy, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "as_of": self.as_of.isoformat(),
            "window_days": self.window_days,
            "recovery_window_days": self.recovery_window_days,
            "policy_version": POLICY_VERSION,
            "totals": self.totals.as_dict(),
            "by_class": [row.as_dict() for row in self.by_class],
            "by_code": [row.as_dict() for row in self.by_code],
            "dunning_observed": {
                "after_attempt": self.dunning_after_attempt.as_dict(),
                "no_attempt": self.dunning_no_attempt.as_dict(),
            },
            "policies": [
                {
                    "decline_class": policy.decline_class.value,
                    "label": policy.label,
                    "retryable": policy.retryable,
                    "next_retry_days": policy.next_retry_days,
                    "recommended_action": policy.recommended_action,
                    "customer_guidance": policy.customer_guidance,
                }
                for policy in self.policies
            ],
            "note": (
                "Event-level and observational. A decline is recovered when "
                "the same invoice has a succeeded payment within the recovery "
                "window. Dunning comparisons are not causal: there is no "
                "control group."
            ),
        }


def _stats(durations: list[float], declines: int) -> RecoveryStats:
    recovered = len(durations)
    return RecoveryStats(
        declines=declines,
        recovered=recovered,
        recovery_rate=round(recovered / declines, 4) if declines else 0.0,
        median_days_to_recovery=(
            round(statistics.median(durations), 2) if durations else None
        ),
    )


def _class_value(payment: Payment) -> str:
    decline_class = payment.decline_class
    if decline_class is None:
        return "unknown"
    return getattr(decline_class, "value", str(decline_class))


def _code_value(payment: Payment) -> str:
    return payment.decline_code or "unknown"


def _class_row(key: str, stats: RecoveryStats) -> ClassRecovery:
    if key == "unknown":
        return ClassRecovery(
            decline_class=key,
            label="Unclassified failure",
            retryable=False,
            next_retry_days=None,
            recommended_action=(
                "Capture a decline reason so this failure can be classified."
            ),
            stats=stats,
        )
    policy = POLICIES[DeclineClass(key)]
    return ClassRecovery(
        decline_class=key,
        label=policy.label,
        retryable=policy.retryable,
        next_retry_days=policy.next_retry_days,
        recommended_action=policy.recommended_action,
        stats=stats,
    )


class RecoveryService:
    def __init__(self, session: Session, *, now: datetime | None = None) -> None:
        self._session = session
        self._now = now or utcnow()

    def report(
        self,
        *,
        window_days: int = 30,
        recovery_window_days: int = 30,
        top_codes: int = 10,
    ) -> RecoveryReport:
        since = self._now - timedelta(days=window_days)
        declines = list(
            self._session.scalars(
                select(Payment)
                .where(
                    Payment.created_at >= since,
                    Payment.created_at <= self._now,
                    or_(
                        Payment.decline_code.is_not(None),
                        Payment.status == PaymentStatus.failed,
                    ),
                )
                .order_by(Payment.created_at)
            ).all()
        )
        policies = tuple(POLICIES[cls] for cls in DeclineClass)
        if not declines:
            return self._empty_report(
                window_days=window_days,
                recovery_window_days=recovery_window_days,
                policies=policies,
            )

        invoice_ids = {payment.invoice_id for payment in declines}
        successes = self._successes(invoice_ids)
        attempts = self._attempts(invoice_ids, since)

        recovered_at: dict[uuid.UUID, datetime | None] = {}
        for payment in declines:
            recovered_at[payment.id] = self._recovery_time(
                payment,
                successes.get(payment.invoice_id, []),
                recovery_window_days=recovery_window_days,
            )

        durations: list[float] = []
        class_durations: dict[str, list[float]] = {key: [] for key in CLASS_ORDER}
        class_declines: dict[str, int] = dict.fromkeys(CLASS_ORDER, 0)
        code_durations: dict[str, list[float]] = {}
        code_declines: dict[str, int] = {}
        code_class: dict[str, str] = {}
        after_durations: list[float] = []
        after_declines = 0
        no_after_durations: list[float] = []
        no_after_declines = 0

        for payment in declines:
            key = _class_value(payment)
            code = _code_value(payment)
            class_declines[key] += 1
            code_declines[code] = code_declines.get(code, 0) + 1
            code_class.setdefault(code, key)

            succeeded_at = recovered_at[payment.id]
            if succeeded_at is not None:
                days = (
                    succeeded_at - payment.created_at
                ).total_seconds() / 86400
                durations.append(days)
                class_durations[key].append(days)
                code_durations.setdefault(code, []).append(days)

            attempted = any(
                payment.created_at < created_at
                <= payment.created_at
                + timedelta(days=recovery_window_days)
                for created_at in attempts.get(payment.invoice_id, ())
            )
            if attempted:
                after_declines += 1
                if succeeded_at is not None:
                    after_durations.append(
                        (succeeded_at - payment.created_at).total_seconds()
                        / 86400
                    )
            else:
                no_after_declines += 1
                if succeeded_at is not None:
                    no_after_durations.append(
                        (succeeded_at - payment.created_at).total_seconds()
                        / 86400
                    )

        by_class = tuple(
            _class_row(key, _stats(class_durations[key], class_declines[key]))
            for key in CLASS_ORDER
        )

        ranked_codes = sorted(
            code_declines.items(), key=lambda item: (-item[1], item[0])
        )[:top_codes]
        by_code = tuple(
            CodeRecovery(
                code=code,
                decline_class=code_class[code],
                stats=_stats(code_durations.get(code, []), count),
            )
            for code, count in ranked_codes
        )

        return RecoveryReport(
            as_of=self._now,
            window_days=window_days,
            recovery_window_days=recovery_window_days,
            totals=_stats(durations, len(declines)),
            by_class=by_class,
            by_code=by_code,
            dunning_after_attempt=_stats(after_durations, after_declines),
            dunning_no_attempt=_stats(no_after_durations, no_after_declines),
            policies=policies,
        )

    def _successes(
        self, invoice_ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, list[datetime]]:
        rows = self._session.execute(
            select(Payment.invoice_id, Payment.succeeded_at).where(
                Payment.invoice_id.in_(invoice_ids),
                Payment.status == PaymentStatus.succeeded,
                Payment.succeeded_at.is_not(None),
            )
        ).all()
        grouped: dict[uuid.UUID, list[datetime]] = {}
        for invoice_id, succeeded_at in rows:
            if succeeded_at is not None:
                grouped.setdefault(invoice_id, []).append(succeeded_at)
        for values in grouped.values():
            values.sort()
        return grouped

    def _attempts(
        self, invoice_ids: set[uuid.UUID], since: datetime
    ) -> dict[uuid.UUID, list[datetime]]:
        rows = self._session.execute(
            select(DunningAttempt.invoice_id, DunningAttempt.created_at).where(
                DunningAttempt.invoice_id.in_(invoice_ids),
                DunningAttempt.created_at >= since,
                DunningAttempt.created_at <= self._now,
            )
        ).all()
        grouped: dict[uuid.UUID, list[datetime]] = {}
        for invoice_id, created_at in rows:
            grouped.setdefault(invoice_id, []).append(created_at)
        return grouped

    def _recovery_time(
        self,
        payment: Payment,
        successes: list[datetime],
        *,
        recovery_window_days: int,
    ) -> datetime | None:
        failed_at = payment.created_at
        latest = failed_at + timedelta(days=recovery_window_days)
        # The successes query includes this payment's own row when it failed
        # and later succeeded in place, so no special case is needed here.
        candidates = [
            succeeded_at
            for succeeded_at in successes
            if failed_at < succeeded_at <= latest
        ]
        return min(candidates) if candidates else None

    def _empty_report(
        self,
        *,
        window_days: int,
        recovery_window_days: int,
        policies: tuple[RetryPolicy, ...],
    ) -> RecoveryReport:
        empty = _stats([], 0)
        by_class = tuple(
            _class_row(key, empty) for key in CLASS_ORDER
        )
        return RecoveryReport(
            as_of=self._now,
            window_days=window_days,
            recovery_window_days=recovery_window_days,
            totals=empty,
            by_class=by_class,
            by_code=(),
            dunning_after_attempt=empty,
            dunning_no_attempt=empty,
            policies=policies,
        )
