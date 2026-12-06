"""Phase 69: time-split churn model evaluation against the Phase 64 rule."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import get_session_factory
from app.models.churn import ChurnRiskSnapshot
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.churn_evaluation import (
    MIN_TEST_SNAPSHOTS,
    MIN_TRAIN_SNAPSHOTS,
    ChurnEvaluationService,
    ChurnSample,
    _coverage,
    _drift,
    _fisher_exact_p,
    _holm,
    _Split,
    _welch_t_p,
)
from app.services.churn_service import tier_for
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    STAFF,
    _catalog,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
HORIZON = 30
TRAIN_DAYS = 60
TEST_DAYS = 10
CUTOFF = NOW.date() - timedelta(days=HORIZON)
TEST_START = CUTOFF - timedelta(days=TEST_DAYS)

EVALUATION = "/api/v1/admin/churn-risk/evaluation"

USAGE_DROP = [
    {"code": "usage_drop", "label": "Usage drop", "points": 25, "detail": "down"}
]
OVERDUE_AND_FAILED = [
    {"code": "overdue_invoices", "label": "Past due", "points": 25, "detail": "late"},
    {"code": "failed_payments", "label": "Failed", "points": 15, "detail": "failed"},
]


def _session() -> Session:
    return get_session_factory()()


def _add_customer(session: Session, email: str) -> User:
    user = User(
        email=email,
        password_hash="not-used",
        full_name="Churn Subject",
        role=UserRole.customer,
    )
    session.add(user)
    session.flush()
    return user


def _add_subscription(
    session: Session,
    user: User,
    catalog: dict,
    *,
    created_at: datetime,
    canceled_at: datetime | None = None,
    status: SubscriptionStatus = SubscriptionStatus.active,
) -> Subscription:
    subscription = Subscription(
        customer_id=user.id,
        plan_id=uuid.UUID(catalog["plan_id"]),
        price_id=uuid.UUID(catalog["price_id"]),
        quantity=1,
        currency="INR",
        unit_amount_minor=99900,
        status=status,
        created_at=created_at,
        current_period_start=created_at,
        current_period_end=created_at + timedelta(days=365),
        canceled_at=canceled_at,
    )
    session.add(subscription)
    session.flush()
    return subscription


def _add_snapshot(
    session: Session,
    user: User,
    day: date,
    *,
    score: int,
    factors: list[dict],
) -> None:
    session.add(
        ChurnRiskSnapshot(
            customer_id=user.id,
            snapshot_date=day,
            score=score,
            tier=tier_for(score),
            factors=factors,
            action="Follow up.",
        )
    )


def _seed_separable_dataset(client: TestClient, session: Session) -> dict:
    """A rule-hostile dataset: the rule ranks retained customers highest.

    Churned customers carry a usage-drop factor (score 25); retained customers
    carry overdue + failed points (score 40). Ranking by score puts the
    retained accounts first, while the factor identity is still learnable.
    """
    catalog = _catalog(client, tax=False)
    train_churned = 12
    train_retained = 12
    # ``test_days`` days starting at ``TEST_START`` and ending at ``CUTOFF``.
    test_churned = 5
    test_retained = 5

    index = 0
    for offset in range(train_churned + train_retained):
        day = TEST_START - timedelta(days=train_retained + train_churned - offset)
        churned = offset < train_churned
        user = _add_customer(session, f"train-{index}@example.com")
        _add_subscription(
            session,
            user,
            catalog,
            created_at=datetime.combine(day, datetime.min.time(), tzinfo=UTC)
            - timedelta(days=10),
            canceled_at=(
                datetime.combine(day, datetime.min.time(), tzinfo=UTC)
                + timedelta(days=5)
                if churned
                else None
            ),
            status=(
                SubscriptionStatus.canceled if churned else SubscriptionStatus.active
            ),
        )
        _add_snapshot(
            session,
            user,
            day,
            score=25 if churned else 40,
            factors=USAGE_DROP if churned else OVERDUE_AND_FAILED,
        )
        index += 1

    for offset in range(test_churned + test_retained):
        day = TEST_START + timedelta(days=offset)
        churned = offset < test_churned
        user = _add_customer(session, f"test-{index}@example.com")
        _add_subscription(
            session,
            user,
            catalog,
            created_at=datetime.combine(day, datetime.min.time(), tzinfo=UTC)
            - timedelta(days=10),
            canceled_at=(
                datetime.combine(day, datetime.min.time(), tzinfo=UTC)
                + timedelta(days=5)
                if churned
                else None
            ),
            status=(
                SubscriptionStatus.canceled if churned else SubscriptionStatus.active
            ),
        )
        _add_snapshot(
            session,
            user,
            day,
            score=25 if churned else 40,
            factors=USAGE_DROP if churned else OVERDUE_AND_FAILED,
        )
        index += 1

    session.commit()
    return catalog


def test_samples_are_split_by_time_and_labelled_from_lifetimes(
    client: TestClient,
) -> None:
    session = _session()
    try:
        _seed_separable_dataset(client, session)
        split = ChurnEvaluationService(session, now=NOW).samples(
            train_days=TRAIN_DAYS, test_days=TEST_DAYS, horizon_days=HORIZON
        )
    finally:
        session.close()

    assert len(split.train) == 24
    assert len(split.test) == 10
    assert split.train_end < split.test_start
    assert max(s.snapshot_date for s in split.train) < split.test_start
    assert min(s.snapshot_date for s in split.test) >= split.test_start
    assert sum(1 for s in split.train if s.churned) == 12
    assert sum(1 for s in split.test if s.churned) == 5


def test_model_beats_the_rule_on_the_held_out_window(client: TestClient) -> None:
    session = _session()
    try:
        _seed_separable_dataset(client, session)
        report = ChurnEvaluationService(session, now=NOW).run(
            train_days=TRAIN_DAYS, test_days=TEST_DAYS, horizon_days=HORIZON
        )
    finally:
        session.close()

    assert report["insufficient_data"] is False
    assert report["k"] == 1
    # The rule ranks the retained accounts first; the model learns the factor.
    assert report["baseline"]["precision_at_k"] == 0.0
    assert report["model"]["precision_at_k"] == 1.0
    assert report["precision_at_k_improvement"] == 1.0
    assert report["promotion_recommended"] is True
    assert report["served"] is False
    assert report["model_details"]["features"][0] == "score"


def test_replacement_subscription_created_after_the_horizon_does_not_retain(
    client: TestClient,
) -> None:
    """A new subscription after the outcome window cannot erase the churn."""
    catalog = _catalog(client, tax=False)
    session = _session()
    try:
        day = TEST_START
        created = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
        user = _add_customer(session, "replacement@example.com")
        _add_subscription(
            session,
            user,
            catalog,
            created_at=created - timedelta(days=10),
            canceled_at=created + timedelta(days=5),
            status=SubscriptionStatus.canceled,
        )
        # Created 10 days after the horizon: not live at the outcome moment.
        _add_subscription(
            session,
            user,
            catalog,
            created_at=created + timedelta(days=HORIZON + 10),
        )
        _add_snapshot(session, user, day, score=25, factors=USAGE_DROP)
        session.commit()

        split = ChurnEvaluationService(session, now=NOW).samples(
            train_days=1, test_days=TEST_DAYS, horizon_days=HORIZON
        )
    finally:
        session.close()

    assert len(split.test) == 1
    assert split.test[0].churned is True


def test_replacement_subscription_before_the_horizon_retains(
    client: TestClient,
) -> None:
    catalog = _catalog(client, tax=False)
    session = _session()
    try:
        day = TEST_START
        created = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
        user = _add_customer(session, "renewed@example.com")
        _add_subscription(
            session,
            user,
            catalog,
            created_at=created - timedelta(days=10),
            canceled_at=created + timedelta(days=5),
            status=SubscriptionStatus.canceled,
        )
        # Live again well before the outcome moment.
        _add_subscription(
            session,
            user,
            catalog,
            created_at=created + timedelta(days=10),
        )
        _add_snapshot(session, user, day, score=25, factors=USAGE_DROP)
        session.commit()

        split = ChurnEvaluationService(session, now=NOW).samples(
            train_days=1, test_days=TEST_DAYS, horizon_days=HORIZON
        )
    finally:
        session.close()

    assert len(split.test) == 1
    assert split.test[0].churned is False


def test_scores_are_withheld_below_the_guards(client: TestClient) -> None:
    session = _session()
    try:
        report = ChurnEvaluationService(session, now=NOW).run(
            train_days=TRAIN_DAYS, test_days=TEST_DAYS, horizon_days=HORIZON
        )
    finally:
        session.close()

    assert report["insufficient_data"] is True
    assert report["train_samples"] == 0
    assert report["test_samples"] == 0
    assert report["baseline"]["precision_at_k"] is None
    assert report["model"]["precision_at_k"] is None
    assert report["promotion_recommended"] is False
    assert report["served"] is False
    assert any(str(MIN_TRAIN_SNAPSHOTS) in reason for reason in report["reasons"])
    assert any(str(MIN_TEST_SNAPSHOTS) in reason for reason in report["reasons"])


def test_endpoint_requires_staff_and_returns_the_report(client: TestClient) -> None:
    _login(client, CUSTOMER)
    forbidden = client.get(EVALUATION)
    assert forbidden.status_code == 403

    _login(client, STAFF)
    response = client.get(EVALUATION)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["served"] is False
    assert body["insufficient_data"] is True
    assert body["horizon_days"] == 30

    assert client.get(f"{EVALUATION}?train_days=0").status_code == 422
    assert client.get(f"{EVALUATION}?horizon_days=999").status_code == 422


def test_admin_can_read_the_evaluation(client: TestClient) -> None:
    _login(client, ADMIN)
    assert client.get(EVALUATION).status_code == 200


def test_customer_coverage_counts_customers_without_a_snapshot(
    client: TestClient,
) -> None:
    """A day can have a snapshot and still miss live customers (Phase 71)."""
    catalog = _catalog(client, tax=False)
    session = _session()
    try:
        start = datetime.combine(TEST_START, datetime.min.time(), tzinfo=UTC)
        covered = _add_customer(session, "covered@example.com")
        missed = _add_customer(session, "missed@example.com")
        for user in (covered, missed):
            _add_subscription(
                session,
                user,
                catalog,
                created_at=start - timedelta(days=10),
            )
        # Only one of the two live customers has a snapshot that day.
        _add_snapshot(session, covered, TEST_START, score=25, factors=USAGE_DROP)
        session.commit()

        split = ChurnEvaluationService(session, now=NOW).samples(
            train_days=1, test_days=TEST_DAYS, horizon_days=HORIZON
        )
        coverage = _coverage(split)
    finally:
        session.close()

    assert coverage["snapshot_days"] == 1
    assert coverage["expected_days"] == TEST_DAYS + 2
    # Both customers are live on every day of the window, but only one has a
    # snapshot, so the honest per-customer measure is far below day coverage.
    assert coverage["customer_days_expected"] == 2 * (TEST_DAYS + 2)
    assert coverage["customer_days_present"] == 1
    assert coverage["customer_coverage_ratio"] < 0.5
    assert coverage["coverage_ratio"] < 0.5
    assert coverage["warning"] is True


def test_drift_tests_detect_a_clear_shift_and_ignore_identical_windows() -> None:
    train = [
        ChurnSample(
            customer_id=uuid.uuid4(),
            snapshot_date=TEST_START - timedelta(days=1),
            score=10 if index % 2 else 20,
            features=(float(10 if index % 2 else 20),),
            churned=bool(index % 2),
        )
        for index in range(20)
    ]
    shifted = [
        ChurnSample(
            customer_id=uuid.uuid4(),
            snapshot_date=TEST_START,
            score=80 if index % 2 else 90,
            features=(float(80 if index % 2 else 90),),
            churned=bool(index % 2),
        )
        for index in range(20)
    ]
    identical = [
        ChurnSample(
            customer_id=uuid.uuid4(),
            snapshot_date=TEST_START,
            score=sample.score,
            features=sample.features,
            churned=sample.churned,
        )
        for sample in train
    ]

    def split_for(test: list[ChurnSample]) -> _Split:
        return _Split(
            train=train,
            test=test,
            train_start=TEST_START - timedelta(days=2),
            train_end=TEST_START - timedelta(days=1),
            test_start=TEST_START,
            test_end=TEST_START + timedelta(days=1),
        )

    shifted_report = _drift(split_for(shifted))
    assert shifted_report["drift_detected"] is True
    assert shifted_report["score_mean_delta"] == 70.0
    assert shifted_report["score_mean_p_value"] is not None
    assert shifted_report["score_mean_p_value"] < 0.05
    assert shifted_report["score_mean_p_adjusted"] is not None
    assert shifted_report["score_mean_p_adjusted"] < 0.05
    # The churn rate is identical in both windows, so that test should not fire.
    assert shifted_report["churn_rate_delta"] == 0.0
    assert shifted_report["churn_rate_p_value"] == 1.0
    assert shifted_report["churn_rate_p_adjusted"] == 1.0
    assert shifted_report["p_value_adjustment"] == "holm"
    assert "Fisher" in shifted_report["method"]

    stable_report = _drift(split_for(identical))
    assert stable_report["drift_detected"] is False
    assert stable_report["score_mean_p_value"] == 1.0
    assert stable_report["churn_rate_p_value"] == 1.0
    assert stable_report["warning"] is None


def test_fisher_exact_matches_the_known_two_by_two_tables() -> None:
    # Identical rates cannot reject the null.
    assert _fisher_exact_p(10, 10, 10, 10) == 1.0
    # A table with no churners has no testable difference.
    assert _fisher_exact_p(0, 20, 0, 20) is None
    # Strongly separated tables reject; the exact p-value is far below 0.05.
    separated = _fisher_exact_p(10, 0, 0, 10)
    assert separated is not None
    assert separated < 0.001
    # The p-value is symmetric in the two rows.
    assert separated == _fisher_exact_p(0, 10, 10, 0)


def test_welch_and_holm_report_adjusted_p_values() -> None:
    # Identical samples: no evidence of a difference.
    assert _welch_t_p([10, 20, 10, 20], [10, 20, 10, 20]) == 1.0
    # A clear shift produces a tiny p-value.
    shifted = _welch_t_p([10, 20, 10, 20], [80, 90, 80, 90])
    assert shifted is not None
    assert shifted < 0.001
    # Too few observations cannot be tested.
    assert _welch_t_p([10], [20]) is None

    adjusted = _holm([0.01, 0.04, None])
    assert adjusted[0] == pytest.approx(0.02)
    assert adjusted[1] == pytest.approx(0.04)
    assert adjusted[2] is None
    # Holm never reports a value below the raw p-value or above 1.
    assert _holm([0.9, 0.8]) == [pytest.approx(1.0), pytest.approx(1.0)]
