"""Churn model operations CLI (Sprint 4).

Examples (run from ``backend/``)::

    python -m app.scripts.churn_model train --persist
    python -m app.scripts.churn_model status
    python -m app.scripts.churn_model activate <run-id> --reviewer-email admin@example.com
    python -m app.scripts.churn_model rollback <artifact-id> --reviewer-email admin@example.com
    python -m app.scripts.churn_model deactivate --reviewer-email admin@example.com

``train`` never activates anything by itself. It evaluates the time-split
dataset and (with ``--persist``) stores an immutable run for review in the
admin UI/API. Activation still requires an effective ``promote`` review on
that run; the CLI cannot bypass the gate.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_session_factory
from app.core.errors import AppError
from app.models.user import User, UserRole
from app.services.churn_evaluation import ChurnEvaluationService
from app.services.churn_evaluation_runs import ChurnEvaluationRunService
from app.services.churn_model import ChurnModelService


def _json_default(value: Any) -> str:
    if isinstance(value, (datetime, uuid.UUID)):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _print(value: object) -> None:
    print(json.dumps(value, indent=2, default=_json_default))


def _reviewer(session: Session, email: str) -> User:
    user = session.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None or user.role is not UserRole.admin or not user.is_active:
        raise SystemExit(f"No active admin account found for {email!r}.")
    return user


def _train(args: argparse.Namespace, session: Session) -> int:
    report = ChurnEvaluationService(session).run(
        train_days=args.train_days,
        test_days=args.test_days,
        horizon_days=args.horizon_days,
    )
    run_id: str | None = None
    if args.persist:
        run = ChurnEvaluationRunService(session).persist(report, actor=None)
        session.commit()
        run_id = str(run.id)
    summary = {
        "persisted": args.persist,
        "run_id": run_id,
        "as_of": report["as_of"],
        "insufficient_data": report["insufficient_data"],
        "reasons": report["reasons"],
        "train_samples": report["train_samples"],
        "test_samples": report["test_samples"],
        "baseline_precision_at_k": report["baseline"]["precision_at_k"],
        "model_precision_at_k": report["model"]["precision_at_k"],
        "precision_at_k_improvement": report["precision_at_k_improvement"],
        "promotion_recommended": report["promotion_recommended"],
        "model_details": report["model_details"],
    }
    _print(summary)
    return 0 if not report["insufficient_data"] else 2


def _status(args: argparse.Namespace, session: Session) -> int:
    _print(ChurnModelService(session).status(window_days=args.window_days))
    return 0


def _activate(args: argparse.Namespace, session: Session) -> int:
    actor = _reviewer(session, args.reviewer_email)
    service = ChurnModelService(session)
    artifact = service.activate(uuid.UUID(args.run_id), actor=actor)
    session.commit()
    _print(service.describe(artifact))
    return 0


def _rollback(args: argparse.Namespace, session: Session) -> int:
    actor = _reviewer(session, args.reviewer_email)
    service = ChurnModelService(session)
    artifact = service.reactivate(uuid.UUID(args.artifact_id), actor=actor)
    session.commit()
    _print(service.describe(artifact))
    return 0


def _deactivate(args: argparse.Namespace, session: Session) -> int:
    actor = _reviewer(session, args.reviewer_email)
    artifact = ChurnModelService(session).deactivate(actor=actor)
    session.commit()
    _print(
        {
            "deactivated": artifact is not None,
            "version": artifact.version if artifact is not None else None,
        }
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Brightloop churn model operations")
    sub = parser.add_subparsers(dest="command", required=True)

    train = sub.add_parser("train", help="evaluate the model and optionally persist a run")
    train.add_argument("--train-days", type=int, default=90)
    train.add_argument("--test-days", type=int, default=30)
    train.add_argument("--horizon-days", type=int, default=30)
    train.add_argument("--persist", action="store_true")
    train.set_defaults(handler=_train)

    status = sub.add_parser("status", help="show the active model and drift report")
    status.add_argument("--window-days", type=int, default=30)
    status.set_defaults(handler=_status)

    activate = sub.add_parser(
        "activate", help="activate a run that carries an effective promote review"
    )
    activate.add_argument("run_id")
    activate.add_argument("--reviewer-email", required=True)
    activate.set_defaults(handler=_activate)

    rollback = sub.add_parser(
        "rollback",
        help="re-serve a prior artifact whose run still passes the promote gate",
    )
    rollback.add_argument("artifact_id")
    rollback.add_argument("--reviewer-email", required=True)
    rollback.set_defaults(handler=_rollback)

    deactivate = sub.add_parser("deactivate", help="deactivate the active model")
    deactivate.add_argument("--reviewer-email", required=True)
    deactivate.set_defaults(handler=_deactivate)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    session = get_session_factory()()
    try:
        return int(args.handler(args, session))
    except AppError as exc:
        session.rollback()
        print(f"error: {exc.message}", file=sys.stderr)
        return 1
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
