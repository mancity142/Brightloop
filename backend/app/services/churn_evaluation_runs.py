"""Persist churn evaluation runs and record human promotion decisions.

Phase 69's evaluation was ephemeral. This service stores a run, lists past
runs and records one initial decision per run. Phase 72 adds append-only
amendments so a wrong call can be corrected without editing the original. It
deliberately does not touch the live score:

- ``promote`` is allowed only for a run that is sufficient *and* whose model
  beat the rule by the Phase 69 margin. It records a recommendation.
- ``hold`` and ``reject`` are always allowed.
- ``served`` is copied from the report (always false today) and never flipped
  by a review or an amendment. Changing what the platform serves is a separate
  code change.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError
from app.core.metrics import increment_counter
from app.models.churn_evaluation import (
    ChurnEvaluationDayLock,
    ChurnEvaluationRun,
    ChurnPromotionDecision,
    ChurnPromotionReview,
    ChurnPromotionReviewAmendment,
)
from app.models.user import User
from app.services.churn_evaluation import ChurnEvaluationService

_DECISION_DOC = "Churn promotion reviews recorded, by decision."
_AMENDMENT_DOC = "Churn promotion review amendments recorded, by decision."


def _date(value: str) -> date:
    return date.fromisoformat(value)


def _datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)


class ChurnEvaluationRunService:
    def __init__(self, session: Session) -> None:
        self._session = session

    # -- Writes -----------------------------------------------------------

    def persist(
        self, report: dict[str, Any], *, actor: User | None
    ) -> ChurnEvaluationRun:
        run = ChurnEvaluationRun(
            as_of=_datetime(str(report["as_of"])),
            train_days=int(report["train_days"]),
            test_days=int(report["test_days"]),
            horizon_days=int(report["horizon_days"]),
            train_window_start=_date(str(report["train_window_start"])),
            train_window_end=_date(str(report["train_window_end"])),
            test_window_start=_date(str(report["test_window_start"])),
            test_window_end=_date(str(report["test_window_end"])),
            train_samples=int(report["train_samples"]),
            test_samples=int(report["test_samples"]),
            train_churned=int(report["train_churned"]),
            test_churned=int(report["test_churned"]),
            insufficient_data=bool(report["insufficient_data"]),
            k=int(report["k"]),
            baseline_precision_at_k=report["baseline"]["precision_at_k"],
            model_precision_at_k=report["model"]["precision_at_k"],
            precision_at_k_improvement=report["precision_at_k_improvement"],
            promotion_recommended=bool(report["promotion_recommended"]),
            served=bool(report["served"]),
            reasons=list(report["reasons"]),
            coverage=dict(report["coverage"]),
            drift=dict(report["drift"]),
            report=report,
            created_by_id=actor.id if actor is not None else None,
        )
        self._session.add(run)
        self._session.flush()
        increment_counter(
            "bl_churn_evaluation_runs_total",
            doc="Churn evaluation runs persisted.",
        )
        return run

    def has_run_for(self, day: date) -> bool:
        """Whether a run was already stored for this business day."""
        day_start = datetime.combine(day, time.min, tzinfo=UTC)
        day_end = day_start + timedelta(days=1)
        return (
            self._session.scalar(
                select(ChurnEvaluationRun.id)
                .where(
                    ChurnEvaluationRun.as_of >= day_start,
                    ChurnEvaluationRun.as_of < day_end,
                )
                .limit(1)
            )
            is not None
        )

    def _claim_day(self, day: date) -> bool:
        """Atomically claim a UTC day for the scheduled run.

        The day is the primary key of ``churn_evaluation_day_locks``, so two
        worker replicas cannot both win: the second insert conflicts and gets
        no row. The claim lives in the same transaction as the run and is
        rolled back if the evaluation fails, letting the next cycle retry.
        """
        result = self._session.execute(
            pg_insert(ChurnEvaluationDayLock)
            .values(day=day)
            .on_conflict_do_nothing(index_elements=[ChurnEvaluationDayLock.day])
            .returning(ChurnEvaluationDayLock.day)
        )
        return result.first() is not None

    def maybe_persist_daily(
        self,
        *,
        now: datetime,
        train_days: int = 90,
        test_days: int = 30,
        horizon_days: int = 30,
    ) -> ChurnEvaluationRun | None:
        """Persist at most one run per business day (worker entry point).

        The worker calls this every minute. The database claim runs first, so
        two replicas cannot both compute and store a run for the same UTC day.
        An insufficient run is still stored: the history is how an operator
        sees coverage improve.
        """
        day = now.astimezone(UTC).date()
        if self.has_run_for(day):
            return None
        if not self._claim_day(day):
            return None
        report = ChurnEvaluationService(self._session, now=now).run(
            train_days=train_days,
            test_days=test_days,
            horizon_days=horizon_days,
        )
        return self.persist(report, actor=None)

    def review(
        self,
        run_id: uuid.UUID,
        *,
        decision: ChurnPromotionDecision,
        note: str | None,
        actor: User,
    ) -> ChurnPromotionReview:
        run = self._get(run_id, for_update=True)
        if decision is ChurnPromotionDecision.promote and (
            run.insufficient_data or not run.promotion_recommended
        ):
            raise ConflictError(
                "This run does not meet the promotion gate; it is insufficient "
                "or the model did not beat the rule. Record hold or reject."
            )
        already = self._session.scalar(
            select(ChurnPromotionReview).where(
                ChurnPromotionReview.run_id == run.id
            )
        )
        if already is not None:
            raise ConflictError("This run has already been reviewed.")
        row = ChurnPromotionReview(
            run_id=run.id,
            decision=decision,
            note=note,
            reviewer_id=actor.id,
        )
        self._session.add(row)
        self._session.flush()
        increment_counter(
            "bl_churn_promotion_reviews_total",
            doc=_DECISION_DOC,
            decision=decision.value,
        )
        return row

    def amend_review(
        self,
        run_id: uuid.UUID,
        *,
        decision: ChurnPromotionDecision,
        note: str | None,
        actor: User,
    ) -> ChurnPromotionReviewAmendment:
        """Append a correction to an existing review.

        The original decision is never edited. ``promote`` is still gated on the
        run's evidence, so an amendment cannot bypass the Phase 69 margin.
        """
        run = self._get(run_id, for_update=True)
        if decision is ChurnPromotionDecision.promote and (
            run.insufficient_data or not run.promotion_recommended
        ):
            raise ConflictError(
                "This run does not meet the promotion gate; it is insufficient "
                "or the model did not beat the rule. Record hold or reject."
            )
        review = self._session.scalar(
            select(ChurnPromotionReview).where(
                ChurnPromotionReview.run_id == run.id
            )
        )
        if review is None:
            raise ConflictError(
                "Review the run before amending the decision."
            )
        row = ChurnPromotionReviewAmendment(
            review_id=review.id,
            decision=decision,
            note=note,
            reviewer_id=actor.id,
        )
        self._session.add(row)
        self._session.flush()
        increment_counter(
            "bl_churn_promotion_amendments_total",
            doc=_AMENDMENT_DOC,
            decision=decision.value,
        )
        return row

    # -- Reads ------------------------------------------------------------

    def list_runs(self, *, limit: int = 50) -> list[ChurnEvaluationRun]:
        return list(
            self._session.scalars(
                select(ChurnEvaluationRun)
                .order_by(
                    ChurnEvaluationRun.created_at.desc(),
                    ChurnEvaluationRun.id.desc(),
                )
                .limit(limit)
            ).all()
        )

    def describe_runs(
        self, runs: list[ChurnEvaluationRun]
    ) -> list[dict[str, Any]]:
        if not runs:
            return []
        run_ids = [run.id for run in runs]
        reviews = {
            review.run_id: review
            for review in self._session.scalars(
                select(ChurnPromotionReview).where(
                    ChurnPromotionReview.run_id.in_(run_ids)
                )
            )
        }
        amendments = self._amendments_for(
            [review.id for review in reviews.values()]
        )
        reviewer_ids = {
            review.reviewer_id for review in reviews.values()
        } | {
            amendment.reviewer_id
            for rows in amendments.values()
            for amendment in rows
        }
        reviewer_emails = self._emails(reviewer_ids)
        creator_ids = {
            run.created_by_id for run in runs if run.created_by_id is not None
        }
        creator_emails = self._emails(creator_ids)
        result: list[dict[str, Any]] = []
        for run in runs:
            review = reviews.get(run.id)
            result.append(
                self.run_as_dict(
                    run,
                    review=review,
                    reviewer_email=(
                        reviewer_emails.get(review.reviewer_id)
                        if review is not None
                        else None
                    ),
                    amendments=(
                        amendments.get(review.id, [])
                        if review is not None
                        else []
                    ),
                    amendment_reviewer_emails=reviewer_emails,
                    creator_email=(
                        creator_emails.get(run.created_by_id)
                        if run.created_by_id is not None
                        else None
                    ),
                )
            )
        return result

    def get_run(self, run_id: uuid.UUID) -> ChurnEvaluationRun:
        return self._get(run_id)

    def describe_run(self, run: ChurnEvaluationRun) -> dict[str, Any]:
        review = self._session.scalar(
            select(ChurnPromotionReview).where(
                ChurnPromotionReview.run_id == run.id
            )
        )
        amendments = (
            self._amendments_for([review.id]).get(review.id, [])
            if review is not None
            else []
        )
        reviewer_ids = (
            {review.reviewer_id} | {row.reviewer_id for row in amendments}
            if review is not None
            else set()
        )
        reviewer_emails = self._emails(reviewer_ids)
        creator_email = (
            self._emails({run.created_by_id}).get(run.created_by_id)
            if run.created_by_id is not None
            else None
        )
        return self.run_as_dict(
            run,
            review=review,
            reviewer_email=(
                reviewer_emails.get(review.reviewer_id)
                if review is not None
                else None
            ),
            amendments=amendments,
            amendment_reviewer_emails=reviewer_emails,
            creator_email=creator_email,
            include_report=True,
        )

    @staticmethod
    def run_as_dict(
        run: ChurnEvaluationRun,
        *,
        review: ChurnPromotionReview | None,
        reviewer_email: str | None,
        creator_email: str | None,
        amendments: list[ChurnPromotionReviewAmendment] | None = None,
        amendment_reviewer_emails: dict[uuid.UUID, str] | None = None,
        include_report: bool = False,
    ) -> dict[str, Any]:
        review_dict: dict[str, Any] | None = None
        history: list[dict[str, Any]] = []
        if review is not None:
            review_dict = {
                "id": str(review.id),
                "decision": review.decision.value,
                "note": review.note,
                "reviewer_email": reviewer_email,
                "created_at": review.created_at.isoformat(),
            }
            history.append({**review_dict, "kind": "review"})
            for amendment in amendments or []:
                history.append(
                    {
                        "id": str(amendment.id),
                        "decision": amendment.decision.value,
                        "note": amendment.note,
                        "reviewer_email": (amendment_reviewer_emails or {}).get(
                            amendment.reviewer_id
                        ),
                        "created_at": amendment.created_at.isoformat(),
                        "kind": "amendment",
                    }
                )
        result: dict[str, Any] = {
            "id": str(run.id),
            "as_of": run.as_of.isoformat(),
            "train_days": run.train_days,
            "test_days": run.test_days,
            "horizon_days": run.horizon_days,
            "train_window_start": run.train_window_start.isoformat(),
            "train_window_end": run.train_window_end.isoformat(),
            "test_window_start": run.test_window_start.isoformat(),
            "test_window_end": run.test_window_end.isoformat(),
            "train_samples": run.train_samples,
            "test_samples": run.test_samples,
            "train_churned": run.train_churned,
            "test_churned": run.test_churned,
            "insufficient_data": run.insufficient_data,
            "reasons": run.reasons,
            "k": run.k,
            "baseline_precision_at_k": run.baseline_precision_at_k,
            "model_precision_at_k": run.model_precision_at_k,
            "precision_at_k_improvement": run.precision_at_k_improvement,
            "promotion_recommended": run.promotion_recommended,
            "served": run.served,
            "coverage": run.coverage,
            "drift": run.drift,
            "created_by_email": creator_email,
            "created_at": run.created_at.isoformat(),
            "review": review_dict,
            "review_history": history,
            "effective_decision": (
                history[-1]["decision"] if history else None
            ),
        }
        if include_report:
            result["report"] = run.report
        return result

    # -- Internals --------------------------------------------------------

    def _amendments_for(
        self, review_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, list[ChurnPromotionReviewAmendment]]:
        grouped: dict[uuid.UUID, list[ChurnPromotionReviewAmendment]] = {}
        if not review_ids:
            return grouped
        for amendment in self._session.scalars(
            select(ChurnPromotionReviewAmendment)
            .where(ChurnPromotionReviewAmendment.review_id.in_(review_ids))
            .order_by(
                ChurnPromotionReviewAmendment.created_at,
                ChurnPromotionReviewAmendment.id,
            )
        ):
            grouped.setdefault(amendment.review_id, []).append(amendment)
        return grouped

    def _get(
        self, run_id: uuid.UUID, *, for_update: bool = False
    ) -> ChurnEvaluationRun:
        statement = select(ChurnEvaluationRun).where(
            ChurnEvaluationRun.id == run_id
        )
        if for_update:
            statement = statement.with_for_update()
        run = self._session.scalars(statement).one_or_none()
        if run is None:
            raise NotFoundError("Churn evaluation run not found.")
        return run

    def _emails(self, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
        if not ids:
            return {}
        return dict(
            self._session.execute(
                select(User.id, User.email).where(User.id.in_(ids))
            ).all()
        )


__all__ = ["ChurnEvaluationRunService"]
