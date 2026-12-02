"""Backtest the empirical dunning-recovery input (Phase 66).

What can and cannot be backtested today, stated plainly:

- The MRR projection itself cannot. The platform never stored what it
  projected in the past, and ``cancel_at_period_end`` is current state rather
  than a historical schedule.
- The other half of the forecast *can* be: the per-step recovery rate fitted
  from dunning attempts and applied to today's overdue balances. This module
  fits that rate on an older train window and scores it on a later test window
  whose recovery outcome is fully resolved.

Method: an attempt is recovered when its invoice was paid between the attempt
and ``RECOVERY_WINDOW_DAYS`` later. The predicted probability for a test
attempt is its step's train rate, falling back to the overall train rate for a
step never seen in train. The Brier score (mean squared error of probability
vs outcome) is compared with a baseline that always predicts the overall train
rate; a positive improvement means the step split added information.

Guards are deliberate: scores are withheld below 20 train and 10 test
attempts. A step is not a randomised treatment - later steps select older,
harder invoices - so a difference is association, not lift. The report says so.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models.dunning import DunningAttempt
from app.models.invoices import Invoice

RECOVERY_WINDOW_DAYS = 30
MIN_TRAIN_ATTEMPTS = 20
MIN_TEST_ATTEMPTS = 10


def _recovered(created_at: datetime, paid_at: datetime | None) -> bool:
    return (
        paid_at is not None
        and created_at <= paid_at <= created_at + timedelta(days=RECOVERY_WINDOW_DAYS)
    )


def _rate(recovered: int, total: int) -> float:
    return round(recovered / total, 4) if total else 0.0


class ForecastBacktestService:
    def __init__(self, session: Session, *, now: datetime | None = None) -> None:
        self._session = session
        self._now = now or utcnow()

    def run(
        self, *, train_days: int = 90, test_days: int = 30
    ) -> dict[str, Any]:
        evaluation_cutoff = self._now - timedelta(days=RECOVERY_WINDOW_DAYS)
        test_start = evaluation_cutoff - timedelta(days=test_days)
        train_start = test_start - timedelta(days=train_days)

        rows = self._session.execute(
            select(
                DunningAttempt.attempt_number,
                DunningAttempt.created_at,
                Invoice.paid_at,
            )
            .join(Invoice, Invoice.id == DunningAttempt.invoice_id)
            .where(
                DunningAttempt.created_at >= train_start,
                DunningAttempt.created_at <= evaluation_cutoff,
            )
        ).all()
        train = [row for row in rows if row.created_at < test_start]
        test = [row for row in rows if row.created_at >= test_start]

        train_totals: dict[int, int] = {}
        train_recovered: dict[int, int] = {}
        for attempt_number, created_at, paid_at in train:
            train_totals[attempt_number] = train_totals.get(attempt_number, 0) + 1
            if _recovered(created_at, paid_at):
                train_recovered[attempt_number] = (
                    train_recovered.get(attempt_number, 0) + 1
                )
        overall = _rate(sum(train_recovered.values()), len(train))
        step_rates = {
            step: _rate(train_recovered.get(step, 0), total)
            for step, total in train_totals.items()
        }

        predictions: list[tuple[int, float, float]] = []
        test_counts: dict[int, list[int]] = {}
        for attempt_number, created_at, paid_at in test:
            predicted = step_rates.get(attempt_number, overall)
            outcome = 1.0 if _recovered(created_at, paid_at) else 0.0
            predictions.append((attempt_number, predicted, outcome))
            bucket = test_counts.setdefault(attempt_number, [0, 0])
            bucket[0] += 1
            bucket[1] += int(outcome)

        brier = (
            sum((predicted - outcome) ** 2 for _, predicted, outcome in predictions)
            / len(predictions)
            if predictions
            else None
        )
        baseline = (
            sum((overall - outcome) ** 2 for _, _, outcome in predictions)
            / len(predictions)
            if predictions
            else None
        )
        predicted_recoveries = (
            round(sum(predicted for _, predicted, _ in predictions), 2)
            if predictions
            else None
        )
        actual_recoveries = (
            int(sum(outcome for _, _, outcome in predictions))
            if predictions
            else None
        )

        reasons: list[str] = []
        if len(train) < MIN_TRAIN_ATTEMPTS:
            reasons.append(
                f"Only {len(train)} train attempt(s); need {MIN_TRAIN_ATTEMPTS}."
            )
        if len(test) < MIN_TEST_ATTEMPTS:
            reasons.append(
                f"Only {len(test)} test attempt(s); need {MIN_TEST_ATTEMPTS}."
            )
        insufficient = bool(reasons)

        steps = []
        for step in sorted(test_counts):
            attempts, recovered = test_counts[step]
            rate = _rate(recovered, attempts)
            predicted = step_rates.get(step, overall)
            steps.append(
                {
                    "step": str(step),
                    "train_attempts": train_totals.get(step, 0),
                    "train_rate": step_rates.get(step, overall),
                    "test_attempts": attempts,
                    "test_recovered": recovered,
                    "test_rate": rate,
                    "absolute_error": round(abs(predicted - rate), 4),
                }
            )

        return {
            "as_of": self._now.isoformat(),
            "train_days": train_days,
            "test_days": test_days,
            "recovery_window_days": RECOVERY_WINDOW_DAYS,
            "train_window_start": train_start.isoformat(),
            "train_window_end": test_start.isoformat(),
            "test_window_start": test_start.isoformat(),
            "test_window_end": evaluation_cutoff.isoformat(),
            "train_attempts": len(train),
            "test_attempts": len(test),
            "insufficient_data": insufficient,
            "reasons": reasons,
            "overall_train_rate": overall if train else None,
            "brier_score": None if insufficient else _round(brier),
            "baseline_brier_score": None if insufficient else _round(baseline),
            "brier_improvement": (
                None
                if insufficient or brier is None or baseline is None
                else round(baseline - brier, 4)
            ),
            "predicted_recoveries": (
                None if insufficient else predicted_recoveries
            ),
            "actual_recoveries": None if insufficient else actual_recoveries,
            "steps": steps,
            "note": (
                "Backtests the dunning-recovery input, not the MRR projection. "
                "A lower Brier score than the overall-rate baseline means the "
                "step split helped on this window; it is association, not lift, "
                "because dunning step is not randomised."
            ),
        }


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 4)


__all__ = [
    "MIN_TEST_ATTEMPTS",
    "MIN_TRAIN_ATTEMPTS",
    "RECOVERY_WINDOW_DAYS",
    "ForecastBacktestService",
]
