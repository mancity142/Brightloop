"""Sprint 3 analytics depth: MRR waterfall, cohorts and recognition edge cases.

These tests drive the executive analytics endpoints with real subscription,
plan-change, churn and annual-prepay data so the expansion / contraction /
churned branches and date/currency filters are exercised end to end.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
from app.core.errors import ValidationError
from app.core.security import hash_password
from app.models.invoices import Invoice
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.analytics_service import AnalyticsService
from app.services.credit_note_pdf import render_credit_note_pdf
from app.services.credit_notes import allocate_proportionally, tax_reversal
from app.services.revenue_recognition import (
    RevenueRecognitionService,
    build_schedule,
    month_segments,
)
from tests.test_plan_change import (  # noqa: F401  (fixture registration)
    _change_body,
    _seed_users,
    _setup,
    _shift_period,
)

pytestmark = pytest.mark.usefixtures("_seed_users")

PASSWORD = "Str0ng!Pass"


def _extra_customers(count: int) -> list[str]:
    session = get_session_factory()()
    try:
        users = [
            User(
                email=f"analytics-cust-{i}@example.com",
                password_hash=hash_password(PASSWORD),
                full_name=f"Analytics Customer {i}",
                role=UserRole.customer,
            )
            for i in range(count)
        ]
        session.add_all(users)
        session.commit()
        return [str(user.id) for user in users]
    finally:
        session.close()


def _subscribe_as(
    client: TestClient, setup: dict, plan: str, customer_id: str
) -> dict:
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": customer_id,
            "plan_id": setup["plans"][plan]["plan_id"],
            "price_id": setup["plans"][plan]["price_id"],
            "tax_rate_id": setup["tax_rate_id"],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _change(client: TestClient, sub_id: str, setup: dict, plan: str) -> None:
    resp = client.post(
        f"/api/v1/subscriptions/{sub_id}/plan-change",
        json=_change_body(setup, plan),
    )
    assert resp.status_code == 200, resp.text


def _month_start(value: datetime) -> datetime:
    return value.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _add_months(value: datetime, months: int) -> datetime:
    index = value.year * 12 + (value.month - 1) + months
    return value.replace(year=index // 12, month=index % 12 + 1, day=1)


def test_mrr_movement_bridge_nrr_and_churn(client: TestClient) -> None:
    setup = _setup(client)
    customers = _extra_customers(5)

    # A: existing Pro upgraded to Max -> expansion +200,000.
    sub_a = _subscribe_as(client, setup, "Pro", customers[0])
    _shift_period(sub_a["id"], start_days=-20, end_days=10)
    _change(client, sub_a["id"], setup, "Max")
    # B: existing Max downgraded to Pro -> contraction 200,000.
    sub_b = _subscribe_as(client, setup, "Max", customers[1])
    _change(client, sub_b["id"], setup, "Pro")
    # C: existing Pro canceled in the window -> churned 99,900.
    sub_c = _subscribe_as(client, setup, "Pro", customers[2])
    # D: existing Max expired without canceled_at -> churned 299,900.
    sub_d = _subscribe_as(client, setup, "Max", customers[3])
    # E: new Pro in the window -> new 99,900.
    sub_e = _subscribe_as(client, setup, "Pro", customers[4])

    now = datetime.now(UTC)
    session = get_session_factory()()
    try:
        old = now - timedelta(days=40)
        rows = {
            str(sub["id"]): session.get(Subscription, uuid.UUID(sub["id"]))
            for sub in (sub_a, sub_b, sub_c, sub_d)
        }
        for row in rows.values():
            assert row is not None
            row.created_at = old
        c = rows[sub_c["id"]]
        assert c is not None
        c.status = SubscriptionStatus.canceled
        c.canceled_at = now
        c.updated_at = now
        d = rows[sub_d["id"]]
        assert d is not None
        d.status = SubscriptionStatus.expired
        d.canceled_at = None
        d.updated_at = now
        session.commit()
    finally:
        session.close()

    window = {
        "start_date": (now - timedelta(days=2)).isoformat(),
        "end_date": (now + timedelta(minutes=1)).isoformat(),
    }
    resp = client.get(
        "/api/v1/admin/analytics/mrr-movement",
        params={**window, "currency": "INR"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["window"]["start_date"].startswith(
        (now - timedelta(days=2)).date().isoformat()
    )
    row = next(r for r in body["movement_by_currency"] if r["currency"] == "INR")
    assert row["starting_mrr_minor"] == 799_600
    assert row["ending_mrr_minor"] == 499_700
    assert row["new_mrr_minor"] == 99_900
    assert row["expansion_mrr_minor"] == 200_000
    assert row["contraction_mrr_minor"] == 200_000
    assert row["churned_mrr_minor"] == 399_800
    assert row["net_new_mrr_minor"] == -299_900
    # ending = starting + new + expansion - contraction - churned
    assert row["ending_mrr_minor"] == (
        row["starting_mrr_minor"]
        + row["new_mrr_minor"]
        + row["expansion_mrr_minor"]
        - row["contraction_mrr_minor"]
        - row["churned_mrr_minor"]
    )
    assert row["nrr_bps"] == 5_000
    assert row["starting_logos"] == 4
    assert row["new_logos"] == 1
    assert row["churned_logos"] == 2
    assert row["logo_churn_bps"] == 5_000
    assert row["revenue_churn_bps"] == 5_000
    arr = next(r for r in body["arr_by_currency"] if r["currency"] == "INR")
    assert arr["amount_minor"] == 499_700 * 12
    # sub_e is the only live subscription created inside the window, the
    # other survivor was created 40 days ago.
    assert sub_e["status"] == "active"

    usd = client.get(
        "/api/v1/admin/analytics/mrr-movement",
        params={**window, "currency": "USD"},
    )
    assert usd.status_code == 200
    assert usd.json()["movement_by_currency"] == []
    assert usd.json()["arr_by_currency"] == []

    bad = client.get(
        "/api/v1/admin/analytics/mrr-movement", params={"currency": "ZZZ"}
    )
    assert bad.status_code == 400


def test_cohort_retention_logo_and_revenue_retention(
    client: TestClient, db_session
) -> None:
    setup = _setup(client)
    customers = _extra_customers(5)
    subs = [
        _subscribe_as(client, setup, "Pro", customers[0]),  # cohort M-2, churns
        _subscribe_as(client, setup, "Max", customers[1]),  # cohort M-2, survives
        _subscribe_as(client, setup, "Pro", customers[2]),  # cohort M-1
        _subscribe_as(client, setup, "Max", customers[3]),  # cohort M-1
        _subscribe_as(client, setup, "Max", customers[4]),  # cohort M-1, expired
    ]

    now = datetime.now(UTC)
    current = _month_start(now)
    m_minus_1 = _add_months(current, -1)
    m_minus_2 = _add_months(current, -2)

    session = get_session_factory()()
    try:
        rows = [session.get(Subscription, uuid.UUID(s["id"])) for s in subs]
        assert all(row is not None for row in rows)
        c1, c2, c3, c4, c5 = rows
        assert c1 and c2 and c3 and c4 and c5
        c1.created_at = m_minus_2 + timedelta(hours=2)
        c1.status = SubscriptionStatus.canceled
        # Canceled one hour before month M-1 starts: retained at M0, gone at M1.
        c1.canceled_at = m_minus_1 - timedelta(hours=1)
        c2.created_at = m_minus_2 + timedelta(hours=3)
        c3.created_at = m_minus_1 + timedelta(hours=2)
        c4.created_at = m_minus_1 + timedelta(hours=3)
        c5.created_at = m_minus_1 + timedelta(hours=4)
        c5.status = SubscriptionStatus.expired
        c5.canceled_at = None
        c5.updated_at = m_minus_1 + timedelta(days=5)
        session.commit()
    finally:
        session.close()

    resp = client.get("/api/v1/admin/analytics/cohorts", params={"months": 12})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["months"] == 12
    assert [c["cohort"] for c in body["cohorts"]] == [
        m_minus_2.date().isoformat(),
        m_minus_1.date().isoformat(),
    ]

    older = body["cohorts"][0]
    assert older["cohort_size"] == 2
    assert older["cohort_mrr_minor"] == 399_800
    m0, m1, m2 = older["months"]
    assert m0["month_offset"] == 0
    assert m0["retained_logos"] == 2
    assert m0["logo_retention_bps"] == 10_000
    assert m0["revenue_retention_bps"] == 10_000
    assert m1["retained_logos"] == 1
    assert m1["logo_retention_bps"] == 5_000
    assert m1["retained_mrr_minor"] == 299_900
    assert m1["revenue_retention_bps"] == 7_501
    assert m2["retained_logos"] == 1

    newer = body["cohorts"][1]
    assert newer["cohort_size"] == 3
    assert newer["cohort_mrr_minor"] == 699_700
    n0, n1 = newer["months"]
    assert n0["logo_retention_bps"] == 10_000
    assert n0["retained_logos"] == 3
    # The expired row has no canceled_at: updated_at (M-1) retains it at M0
    # and churns it at M1.
    assert n1["retained_logos"] == 2
    assert n1["logo_retention_bps"] == 6_667
    assert n1["revenue_retention_bps"] == 5_714

    inr = client.get(
        "/api/v1/admin/analytics/cohorts",
        params={"months": 3, "currency": "INR"},
    )
    assert inr.status_code == 200
    assert len(inr.json()["cohorts"]) == 2
    usd = client.get(
        "/api/v1/admin/analytics/cohorts",
        params={"months": 3, "currency": "USD"},
    )
    assert usd.status_code == 200
    assert usd.json()["cohorts"] == []
    current_month_only = client.get(
        "/api/v1/admin/analytics/cohorts", params={"months": 1}
    )
    assert current_month_only.json()["cohorts"] == []

    # Service-level validation paths not reachable through the Query guards.
    service = AnalyticsService(db_session)
    with pytest.raises(ValidationError):
        service.cohort_retention(months=0)
    with pytest.raises(ValidationError):
        service.cohort_retention(months=25)
    with pytest.raises(ValidationError):
        service.mrr_movement(currency="ZZZ")

    # A 24-month window looking 21 months ahead keeps both cohorts in range
    # and caps each at M0..M11 (the 12-month retention matrix).
    long_matrix = service.cohort_retention(
        months=24, as_of=_add_months(now, 21)
    )
    assert long_matrix["cohorts"]
    assert all(len(c["months"]) == 12 for c in long_matrix["cohorts"])


def test_revenue_recognition_filters_and_csv(client: TestClient, db_session) -> None:
    setup = _setup(client)
    customers = _extra_customers(1)
    # Annual plan prepaid in full (18% GST from setup, paid with the total), so
    # the invoice total is recognised straight-line over 12 months.
    product = client.post("/api/v1/products", json={"name": "Annual product"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Annual", "interval_unit": "year", "interval_count": 1},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 1_200_000},
    ).json()
    sub = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": customers[0],
            "plan_id": plan["id"],
            "price_id": price["id"],
            "tax_rate_id": setup["tax_rate_id"],
        },
    )
    assert sub.status_code == 201, sub.text
    invoices = client.get(
        "/api/v1/invoices", params={"subscription_id": sub.json()["id"]}
    ).json()
    invoice = invoices[0]
    paid = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"]},
    )
    assert paid.status_code == 201, paid.text

    now = datetime.now(UTC)
    params = {
        "start_date": (now - timedelta(days=1)).isoformat(),
        "end_date": (now + timedelta(days=1)).isoformat(),
    }
    report = client.get(
        "/api/v1/admin/analytics/revenue-recognition",
        params={**params, "currency": "INR"},
    )
    assert report.status_code == 200, report.text
    row = next(
        r for r in report.json()["by_currency"] if r["currency"] == "INR"
    )
    assert row["cash_collected_minor"] == invoice["total_minor"]
    assert row["deferred_balance_minor"] > 0
    assert row["recognized_minor"] >= 0
    assert (
        row["recognized_minor"] + row["deferred_balance_minor"]
        == invoice["total_minor"]
    )

    usd = client.get(
        "/api/v1/admin/analytics/revenue-recognition",
        params={**params, "currency": "USD"},
    )
    assert usd.status_code == 200
    assert usd.json()["by_currency"] == []
    bad = client.get(
        "/api/v1/admin/analytics/revenue-recognition",
        params={"currency": "ZZZ"},
    )
    assert bad.status_code == 400

    csv_inr = client.get(
        "/api/v1/admin/analytics/revenue-recognition.csv",
        params={**params, "currency": "INR"},
    )
    assert csv_inr.status_code == 200
    assert "currency,cash_collected_minor,recognized_minor,deferred_balance_minor" in (
        csv_inr.text
    )
    assert "INR," in csv_inr.text
    csv_usd = client.get(
        "/api/v1/admin/analytics/revenue-recognition.csv",
        params={**params, "currency": "USD"},
    )
    assert csv_usd.status_code == 200
    assert "INR" not in csv_usd.text

    # ensure_schedule is idempotent: the paid invoice already has its rows.
    session = get_session_factory()()
    try:
        stored = session.get(Invoice, uuid.UUID(invoice["id"]))
        assert stored is not None
        assert RevenueRecognitionService(session).ensure_schedule(stored) == []
    finally:
        session.close()


def test_accounting_pure_helpers_edge_cases() -> None:
    assert allocate_proportionally(10, []) == []
    assert allocate_proportionally(11, [1, 1, 1]) == [3, 4, 4]
    assert allocate_proportionally(10, [2, 0, 2]) == [5, 0, 5]
    assert allocate_proportionally(10, [0, 0]) == [10, 0]

    assert tax_reversal(50, total_minor=0, tax_minor=18, already_refunded_minor=0) == 0
    assert tax_reversal(50, total_minor=100, tax_minor=0, already_refunded_minor=0) == 0
    first = tax_reversal(50, total_minor=100, tax_minor=18, already_refunded_minor=0)
    second = tax_reversal(
        50, total_minor=100, tax_minor=18, already_refunded_minor=50
    )
    assert first + second == 18
    assert (
        tax_reversal(500, total_minor=100, tax_minor=18, already_refunded_minor=80)
        == tax_reversal(20, total_minor=100, tax_minor=18, already_refunded_minor=80)
    )

    start = datetime(2026, 1, 15, tzinfo=UTC)
    assert month_segments(start, start) == [(start, start)]
    zero_window = build_schedule(
        type(
            "InvoiceStub",
            (),
            {
                "total_minor": 500,
                "period_start": start,
                "period_end": start,
            },
        )()
    )
    assert len(zero_window) == 1
    assert zero_window[0]["recognized_minor"] == 500
    assert zero_window[0]["deferred_minor"] == 0

    # A 12-month service window spans 13 calendar-month segments (two partial
    # January pieces); the schedule still sums exactly to the invoice total.
    annual = type(
        "InvoiceStub",
        (),
        {
            "total_minor": 1_200_001,
            "period_start": start,
            "period_end": datetime(2027, 1, 15, tzinfo=UTC),
        },
    )()
    schedule = build_schedule(annual)
    assert len(schedule) == 13
    assert sum(row["recognized_minor"] for row in schedule) == 1_200_001
    assert schedule[-1]["deferred_minor"] == 0

    with pytest.raises(ValueError):
        render_credit_note_pdf({"not": "a credit note"})
    with pytest.raises(ValueError):
        render_credit_note_pdf([])  # type: ignore[arg-type]
