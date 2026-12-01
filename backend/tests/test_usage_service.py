"""Phase 63: usage ingestion, idempotency and read-time aggregation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import get_session_factory
from app.core.errors import NotFoundError, PermissionDeniedError, UnprocessableError
from app.models.usage import UsageEvent
from app.models.user import User, UserRole
from app.services.usage_service import (
    MAX_BATCH_SIZE,
    UsageSample,
    UsageService,
    normalize_metric_key,
)
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    STAFF,
    _create_subscription,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

NOW = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)


def _session() -> Session:
    return get_session_factory()()


def _user(session: Session, email: str) -> User:
    return session.scalars(select(User).where(User.email == email)).one()


def _sample(
    quantity: int = 10,
    *,
    at: datetime | None = None,
    key: str = "api.calls",
    idem: str | None = None,
) -> UsageSample:
    return UsageSample(
        metric_key=key,
        quantity=quantity,
        occurred_at=at or NOW,
        idempotency_key=idem,
    )


# --------------------------------------------------------------------------- #
# Validation is plain Python; no database needed
# --------------------------------------------------------------------------- #


def test_metric_keys_are_normalized_and_validated() -> None:
    assert normalize_metric_key("  API.Calls ") == "api.calls"
    assert normalize_metric_key("storage.gb_hours") == "storage.gb_hours"
    for bad in ("", "-leading", "has space", "UPPER!", "x" * 101):
        with pytest.raises(UnprocessableError):
            normalize_metric_key(bad)


# --------------------------------------------------------------------------- #
# Ingestion
# --------------------------------------------------------------------------- #


def test_customer_reports_own_usage_and_reads_it_back(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        customer = _user(session, CUSTOMER)
        result = UsageService(session).record(
            uuid.UUID(sub["id"]),
            [_sample(10, idem="a"), _sample(5, idem="b")],
            actor=customer,
        )
        session.commit()

        assert (result.accepted, result.duplicates) == (2, 0)
        summary = UsageService(session).summarize(
            uuid.UUID(sub["id"]), actor=customer
        )
    finally:
        session.close()

    assert [(m.metric_key, m.quantity, m.events) for m in summary] == [
        ("api.calls", 15, 2)
    ]


def test_customer_cannot_report_or_read_another_customers_usage(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        intruder = User(
            email="intruder@example.com",
            password_hash="x",
            full_name="Intruder",
            role=UserRole.customer,
        )
        session.add(intruder)
        session.commit()
        service = UsageService(session)
        with pytest.raises(PermissionDeniedError):
            service.record(uuid.UUID(sub["id"]), [_sample()], actor=intruder)
        with pytest.raises(PermissionDeniedError):
            service.summarize(uuid.UUID(sub["id"]), actor=intruder)
    finally:
        session.close()


def test_staff_may_report_for_any_subscription(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        result = UsageService(session).record(
            uuid.UUID(sub["id"]), [_sample()], actor=_user(session, STAFF)
        )
        session.commit()
    finally:
        session.close()
    assert result.accepted == 1


def test_unknown_subscription_is_a_404(client: TestClient) -> None:
    session = _session()
    try:
        with pytest.raises(NotFoundError):
            UsageService(session).record(
                uuid.uuid4(), [_sample()], actor=_user(session, ADMIN)
            )
    finally:
        session.close()


def test_replayed_batch_inserts_zero_new_rows(client: TestClient) -> None:
    sub = _create_subscription(client)
    batch = [_sample(10, idem="a"), _sample(4, idem="b")]
    session = _session()
    try:
        service = UsageService(session)
        actor = _user(session, CUSTOMER)
        first = service.record(uuid.UUID(sub["id"]), batch, actor=actor)
        session.commit()
        second = service.record(uuid.UUID(sub["id"]), batch, actor=actor)
        session.commit()
        stored = session.scalar(
            select(func.count(UsageEvent.id)).where(
                UsageEvent.subscription_id == uuid.UUID(sub["id"])
            )
        )
    finally:
        session.close()

    assert (first.accepted, first.duplicates) == (2, 0)
    assert (second.accepted, second.duplicates) == (0, 2)
    assert stored == 2


def test_duplicate_keys_inside_one_batch_count_once(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        result = UsageService(session).record(
            uuid.UUID(sub["id"]),
            [_sample(7, idem="same"), _sample(7, idem="same")],
            actor=_user(session, CUSTOMER),
        )
        session.commit()
    finally:
        session.close()
    assert (result.accepted, result.duplicates) == (1, 1)


def test_rows_without_a_key_are_all_recorded(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        result = UsageService(session).record(
            uuid.UUID(sub["id"]),
            [_sample(1), _sample(2)],
            actor=_user(session, CUSTOMER),
        )
        session.commit()
    finally:
        session.close()
    assert (result.accepted, result.duplicates) == (2, 0)


@pytest.mark.parametrize(
    "sample",
    [
        _sample(0),
        _sample(-3),
        UsageSample(
            metric_key="api.calls",
            quantity=1,
            occurred_at=datetime(2026, 6, 30, 12, 0),  # naive
        ),
        _sample(at=NOW + timedelta(hours=1)),
    ],
)
def test_invalid_samples_are_rejected(
    client: TestClient, sample: UsageSample
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        with pytest.raises(UnprocessableError):
            UsageService(session).record(
                uuid.UUID(sub["id"]),
                [sample],
                actor=_user(session, CUSTOMER),
                now=NOW,
            )
    finally:
        session.close()


def test_batch_size_is_bounded(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        service = UsageService(session)
        actor = _user(session, CUSTOMER)
        with pytest.raises(UnprocessableError):
            service.record(uuid.UUID(sub["id"]), [], actor=actor)
        with pytest.raises(UnprocessableError):
            service.record(
                uuid.UUID(sub["id"]),
                [_sample(1) for _ in range(MAX_BATCH_SIZE + 1)],
                actor=actor,
            )
    finally:
        session.close()


def test_database_rejects_usage_for_the_wrong_customer(client: TestClient) -> None:
    """The composite foreign key is the guarantee, not the service layer."""
    sub = _create_subscription(client)
    session = _session()
    try:
        other = User(
            email="other@example.com",
            password_hash="x",
            full_name="Other",
            role=UserRole.customer,
        )
        session.add(other)
        session.commit()
        session.add(
            UsageEvent(
                subscription_id=uuid.UUID(sub["id"]),
                customer_id=other.id,
                metric_key="api.calls",
                quantity=1,
                occurred_at=NOW,
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
    finally:
        session.rollback()
        session.close()


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #


def test_summary_filters_by_metric_and_window(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        actor = _user(session, CUSTOMER)
        service = UsageService(session)
        service.record(
            uuid.UUID(sub["id"]),
            [
                _sample(10, key="api.calls", at=NOW - timedelta(days=2)),
                _sample(3, key="storage.gb", at=NOW - timedelta(days=1)),
                _sample(5, key="api.calls", at=NOW),
            ],
            actor=actor,
        )
        session.commit()

        filtered = service.summarize(
            uuid.UUID(sub["id"]),
            actor=actor,
            metric_key="API.CALLS",
            since=NOW - timedelta(days=1),
        )
    finally:
        session.close()

    assert [(m.metric_key, m.quantity, m.events) for m in filtered] == [
        ("api.calls", 5, 1)
    ]


def test_daily_series_uses_utc_days(client: TestClient) -> None:
    sub = _create_subscription(client)
    # 23:30 UTC and 00:30 UTC are different days; 23:30 in +02:00 is 21:30 UTC
    # and must land on the same UTC day as the first sample, not on its local
    # calendar day.
    late = datetime(2026, 6, 29, 23, 30, tzinfo=UTC)
    next_day = datetime(2026, 6, 30, 0, 30, tzinfo=UTC)
    local = datetime(
        2026, 6, 30, 0, 30, tzinfo=timezone(timedelta(hours=2))
    )  # 2026-06-29 22:30 UTC
    session = _session()
    try:
        actor = _user(session, CUSTOMER)
        service = UsageService(session)
        service.record(
            uuid.UUID(sub["id"]),
            [
                _sample(1, at=late),
                _sample(2, at=local),
                _sample(4, at=next_day),
            ],
            actor=actor,
        )
        session.commit()
        series = service.daily(
            uuid.UUID(sub["id"]),
            "api.calls",
            actor=actor,
            since=late - timedelta(days=1),
            until=next_day + timedelta(days=1),
        )
    finally:
        session.close()

    assert [(d.day.isoformat(), d.quantity, d.events) for d in series] == [
        ("2026-06-29", 3, 2),
        ("2026-06-30", 4, 1),
    ]


def test_daily_rejects_an_inverted_window(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        with pytest.raises(UnprocessableError):
            UsageService(session).daily(
                uuid.UUID(sub["id"]),
                "api.calls",
                actor=_user(session, CUSTOMER),
                since=NOW,
                until=NOW - timedelta(days=1),
            )
    finally:
        session.close()


def test_daily_returns_no_rows_for_a_metric_with_no_usage(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        series = UsageService(session).daily(
            uuid.UUID(sub["id"]),
            "never.reported",
            actor=_user(session, CUSTOMER),
            since=NOW - timedelta(days=1),
            until=NOW,
        )
    finally:
        session.close()
    assert series == []
