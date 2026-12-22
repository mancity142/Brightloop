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
- The dunning split (attempted vs not) is **observational**. Invoices that
  receive a reminder may differ systematically from those that do not, so it
  is reported as a signal, never as lift.
- The **holdout** block (Sprint 4) is the causal comparison. The ladder
  assigns invoices deterministically by an invoice-id hash before any action
  and persists the arm; the control arm receives no retry, reminder, final
  notice or suspension. Lift is treated minus control recovery rate, with a
  two-sided Fisher exact p-value. It measures the ladder's effect on cash
  recovery, not on retention: holdout invoices are not suspended, so their
  subscriptions stay active through the recovery window.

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
from app.core.config import get_settings
from app.models.dunning import DunningAttempt
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import DeclineClass, Payment, PaymentStatus
from app.services.churn_evaluation import _fisher_exact_p
from app.services.declines import POLICIES, POLICY_VERSION, RetryPolicy
from app.services.dunning import is_holdout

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
class HoldoutArm:
    invoices: int
    recovered: int
    recovery_rate: float
    median_days_to_recovery: float | None

    def as_dict(self) -> dict[str, object]:
        return {
            "invoices": self.invoices,
            "recovered": self.recovered,
            "recovery_rate": self.recovery_rate,
            "median_days_to_recovery": self.median_days_to_recovery,
        }


@dataclass(frozen=True)
class HoldoutComparison:
    """Randomized treated-vs-control recovery comparison (Sprint 4)."""

    available: bool
    holdout_percent: int
    treated: HoldoutArm
    control: HoldoutArm
    absolute_lift: float | None
    relative_lift: float | None
    p_value: float | None
    significant: bool
    method: str
    note: str

    def as_dict(self) -> dict[str, object]:
        return {
            "available": self.available,
            "holdout_percent": self.holdout_percent,
            "assignment": "sha256(invoice_id) bucket < holdout_percent",
            "treated": self.treated.as_dict(),
            "control": self.control.as_dict(),
            "absolute_lift": self.absolute_lift,
            "relative_lift": self.relative_lift,
            "p_value": self.p_value,
            "significant": self.significant,
            "method": self.method,
            "note": self.note,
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
    holdout: HoldoutComparison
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
            "holdout": self.holdout.as_dict(),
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
                "Event-level and observational: the after-attempt vs no-attempt "
                "split is not causal (no randomisation). The holdout block is "
                "the causal comparison: invoices are split deterministically by "
                "an invoice-id hash into a treated arm and a no-dunning control "
                "arm, and recovery is measured per overdue invoice from its due "
                "date to the recovery window."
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
        holdout = self._holdout_comparison(
            window_days=window_days,
            recovery_window_days=recovery_window_days,
        )
        if not declines:
            return self._empty_report(
                window_days=window_days,
                recovery_window_days=recovery_window_days,
                policies=policies,
                holdout=holdout,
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
            holdout=holdout,
            policies=policies,
        )

    def _holdout_comparison(
        self, *, window_days: int, recovery_window_days: int
    ) -> HoldoutComparison:
        """Treated vs no-dunning control recovery over overdue invoices.

        Cohort: invoices due inside the report window that had an overdue
        experience - still open, or carrying a dunning attempt or a failed
        payment. Recovery: a succeeded payment after the due date and within
        the recovery window (capped at ``now``). Arms: the persisted
        ``dunning_holdout`` flag, or the deterministic hash for invoices the
        ladder has not seen yet.
        """
        percent = get_settings().dunning_holdout_percent
        method = (
            "Invoice-level randomised holdout. Arm is assigned before any "
            "collection action by sha256('dunning-holdout:{invoice_id}')[:4] "
            "% 100 < holdout percentage and persisted on the invoice at first "
            "ladder encounter. Cohort: invoices due in the window that were "
            "still open or had a dunning attempt or failed payment. Recovered: "
            "a succeeded payment strictly after the due date and within the "
            "recovery window. Lift = treated rate - control rate; p-value is "
            "a two-sided Fisher exact test (normal approximation above 5,000 "
            "invoices)."
        )
        note = (
            "This is the causal estimate because assignment depends only on "
            "the invoice id, not on customer behaviour. Changing the holdout "
            "percentage later does not reshuffle history: the arm is stored "
            "per invoice. Small cohorts give wide uncertainty - a "
            "non-significant p-value means 'not measured yet', not 'no "
            "effect'. The outcome is cash recovery, not retention: control "
            "invoices are never suspended."
        )
        empty_arm = HoldoutArm(
            invoices=0, recovered=0, recovery_rate=0.0, median_days_to_recovery=None
        )
        if percent <= 0:
            return HoldoutComparison(
                available=False,
                holdout_percent=percent,
                treated=empty_arm,
                control=empty_arm,
                absolute_lift=None,
                relative_lift=None,
                p_value=None,
                significant=False,
                method=method,
                note=(
                    "Holdout is disabled (DUNNING_HOLDOUT_PERCENT=0), so no "
                    "randomised comparison exists. " + note
                ),
            )

        since = self._now - timedelta(days=window_days)
        cohort = list(
            self._session.scalars(
                select(Invoice).where(
                    Invoice.due_date >= since,
                    Invoice.due_date <= self._now,
                    or_(
                        Invoice.status == InvoiceStatus.open,
                        Invoice.id.in_(select(DunningAttempt.invoice_id)),
                        Invoice.id.in_(
                            select(Payment.invoice_id).where(
                                Payment.status == PaymentStatus.failed
                            )
                        ),
                    ),
                )
            ).all()
        )
        successes: dict[uuid.UUID, list[datetime]] = {}
        if cohort:
            rows = self._session.execute(
                select(Payment.invoice_id, Payment.succeeded_at).where(
                    Payment.invoice_id.in_([invoice.id for invoice in cohort]),
                    Payment.status == PaymentStatus.succeeded,
                    Payment.succeeded_at.is_not(None),
                )
            ).all()
            for invoice_id, succeeded_at in rows:
                if succeeded_at is not None:
                    successes.setdefault(invoice_id, []).append(succeeded_at)

        counts: dict[bool, int] = {False: 0, True: 0}
        durations: dict[bool, list[float]] = {False: [], True: []}
        for invoice in cohort:
            arm = invoice.dunning_holdout
            if arm is None:
                arm = is_holdout(invoice.id, percent)
            counts[arm] += 1
            due = invoice.due_date
            latest = min(due + timedelta(days=recovery_window_days), self._now)
            candidates = [
                at for at in successes.get(invoice.id, []) if due < at <= latest
            ]
            if candidates:
                durations[arm].append(
                    (min(candidates) - due).total_seconds() / 86400
                )

        def _arm(holdout: bool) -> HoldoutArm:
            total = counts[holdout]
            recovered = len(durations[holdout])
            return HoldoutArm(
                invoices=total,
                recovered=recovered,
                recovery_rate=round(recovered / total, 4) if total else 0.0,
                median_days_to_recovery=(
                    round(statistics.median(durations[holdout]), 2)
                    if durations[holdout]
                    else None
                ),
            )

        treated = _arm(False)
        control = _arm(True)
        available = treated.invoices > 0 and control.invoices > 0
        absolute_lift: float | None = None
        relative_lift: float | None = None
        p_value: float | None = None
        significant = False
        if available:
            treated_rate = treated.recovered / treated.invoices
            control_rate = control.recovered / control.invoices
            absolute_lift = round(treated_rate - control_rate, 4)
            relative_lift = (
                round(absolute_lift / control_rate, 4)
                if control_rate > 0
                else None
            )
            p_value = _fisher_exact_p(
                treated.recovered,
                treated.invoices - treated.recovered,
                control.recovered,
                control.invoices - control.recovered,
            )
            significant = p_value is not None and p_value < 0.05
        return HoldoutComparison(
            available=available,
            holdout_percent=percent,
            treated=treated,
            control=control,
            absolute_lift=absolute_lift,
            relative_lift=relative_lift,
            p_value=p_value,
            significant=significant,
            method=method,
            note=note,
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
        holdout: HoldoutComparison,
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
            holdout=holdout,
            policies=policies,
        )
