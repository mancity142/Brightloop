"""Sprint 3: market-leader upgrades.

Covers the four workstreams end to end through the same paths production uses:

1. saved, tokenized payment methods and active dunning retries;
2. MRR movement / cohort analytics and self-serve cancellation retention;
3. credit notes with proportional tax and revenue recognition;
4. security hardening (lockout, CSRF), keyset pagination and audit redaction.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.errors import GatewayError
from app.core.security import hash_password
from app.models.audit import AuditLog
from app.models.discounts import Discount
from app.models.invoices import Invoice
from app.models.payments import Payment, Refund
from app.models.recognition import RevenueScheduleEntry
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.dunning import run_dunning_ladder
from app.services.gateways import MockGateway
from app.services.payment_service import PaymentService

ADMIN = "admin@example.com"
STAFF = "staff@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_sprint3_users")


@pytest.fixture()
def _seed_sprint3_users(client: TestClient) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        session.add_all(
            [
                User(
                    email=ADMIN,
                    password_hash=hash_password(PASSWORD),
                    full_name="Admin",
                    role=UserRole.admin,
                ),
                User(
                    email=STAFF,
                    password_hash=hash_password(PASSWORD),
                    full_name="Staffer",
                    role=UserRole.staff,
                ),
                User(
                    email=CUSTOMER,
                    password_hash=hash_password(PASSWORD),
                    full_name="Customer",
                    role=UserRole.customer,
                ),
            ]
        )
        session.commit()
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _login(client: TestClient, email: str, password: str = PASSWORD) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )
    assert resp.status_code == 200, resp.text


def _catalog(
    client: TestClient,
    *,
    unit: str = "month",
    amount: int = 999_00,
    tax: bool = True,
) -> dict:
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": unit, "interval_count": 1},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": amount},
    ).json()
    tax_rate = (
        client.post(
            "/api/v1/taxes", json={"name": "GST", "basis_points": 1800}
        ).json()
        if tax
        else None
    )
    return {
        "plan_id": plan["id"],
        "price_id": price["id"],
        "tax_rate_id": tax_rate["id"] if tax_rate else None,
    }


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _subscribe(client: TestClient, catalog: dict) -> dict:
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": _customer_id(client),
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "tax_rate_id": catalog.get("tax_rate_id"),
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _invoice(client: TestClient, subscription_id: str) -> dict:
    rows = client.get(
        "/api/v1/invoices", params={"subscription_id": subscription_id}
    ).json()
    assert rows, "subscription has no invoice"
    return rows[0]


def _attach_method(
    client: TestClient,
    *,
    token: str,
    gateway: str = "mock",
    make_default: bool = True,
) -> dict:
    payload = {
        "customer_id": _customer_id(client),
        "gateway": gateway,
        "gateway_method_id": token,
        "brand": "visa",
        "last4": "4242",
        "exp_month": 12,
        "exp_year": 2030,
        "make_default": make_default,
    }
    resp = client.post("/api/v1/payment-methods", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _pay(client: TestClient, invoice: dict) -> dict:
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"]},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _set_due_date(subscription_id: str, *, days_from_now: int) -> None:
    session = get_session_factory()()
    try:
        invoice = session.scalar(
            select(Invoice).where(
                Invoice.subscription_id == uuid.UUID(subscription_id)
            )
        )
        assert invoice is not None
        invoice.due_date = datetime.now(UTC) + timedelta(days=days_from_now)
        session.commit()
    finally:
        session.close()


def _session_rows(model, *where):  # type: ignore[no-untyped-def]
    session = get_session_factory()()
    try:
        return list(session.scalars(select(model).where(*where)))
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Workstream 1: saved methods, auto-charge and active dunning retries
# --------------------------------------------------------------------------- #


def test_saved_method_rejects_pan_and_switches_default(client: TestClient) -> None:
    _login(client, ADMIN)
    first = _attach_method(client, token="pm_first")
    assert first["is_default"] is True
    second = _attach_method(client, token="pm_second")
    assert second["is_default"] is True

    methods = client.get("/api/v1/payment-methods").json()
    defaults = [m for m in methods if m["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["id"] == second["id"]
    # The stored token is a server-side secret and is never echoed back; the
    # response carries only display metadata.
    assert "gateway_method_id" not in methods[0]
    assert all("card_number" not in m for m in methods)

    raw = client.post(
        "/api/v1/payment-methods",
        json={
            "customer_id": _customer_id(client),
            "gateway": "mock",
            "gateway_method_id": "4111111111111111",
        },
    )
    assert raw.status_code == 400
    assert "raw card" in raw.text

    _login(client, CUSTOMER)
    own = client.get("/api/v1/payment-methods").json()
    assert len(own) == 2
    removed = client.delete(f"/api/v1/payment-methods/{second['id']}")
    assert removed.status_code == 200
    assert removed.json()["status"] == "removed"
    denied = client.post(f"/api/v1/payment-methods/{second['id']}/default")
    assert denied.status_code == 400


def test_saved_method_auto_charges_renewal_on_issue(client: TestClient) -> None:
    _login(client, ADMIN)
    _attach_method(client, token="pm_ok")
    sub = _subscribe(client, _catalog(client, amount=50_000, tax=False))

    invoice = _invoice(client, sub["id"])
    assert invoice["status"] == "paid"
    payments = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    assert len(payments) == 1
    assert payments[0]["status"] == "succeeded"
    assert payments[0]["note"] == "auto_charge:1"
    assert payments[0]["amount_minor"] == 50_000


def test_hard_decline_stops_retries_and_soft_decline_retries(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    _attach_method(client, token="pm_decline_hard")
    hard = _subscribe(client, _catalog(client, amount=40_000, tax=False))
    hard_invoice = _invoice(client, hard["id"])
    assert hard_invoice["status"] == "open"
    _set_due_date(hard["id"], days_from_now=-1)

    session = get_session_factory()()
    try:
        stats = run_dunning_ladder(session)
        session.commit()
    finally:
        session.close()
    # The issuance charge already failed hard: the ladder sends the reminder
    # but must not hammer the same instrument again.
    assert stats["auto_declined"] == 0
    assert stats["auto_charged"] == 0
    hard_payments = _session_rows(
        Payment, Payment.invoice_id == uuid.UUID(hard_invoice["id"])
    )
    assert len(hard_payments) == 1

    # A different invoice collected with a soft-decline token: the ladder
    # retries actively and records the second failure (attempt 2).
    _attach_method(client, token="pm_decline_soft")
    soft = _subscribe(client, _catalog(client, amount=45_000, tax=False))
    soft_invoice = _invoice(client, soft["id"])
    assert soft_invoice["status"] == "open"
    _set_due_date(soft["id"], days_from_now=-1)
    session = get_session_factory()()
    try:
        stats = run_dunning_ladder(session)
        session.commit()
    finally:
        session.close()
    assert stats["auto_declined"] >= 1
    soft_payments = _session_rows(
        Payment, Payment.invoice_id == uuid.UUID(soft_invoice["id"])
    )
    assert len(soft_payments) >= 2
    assert any(p.decline_class is not None for p in soft_payments)


def test_saved_method_validation_rejects_bad_metadata(client: TestClient) -> None:
    _login(client, ADMIN)
    base = {
        "customer_id": _customer_id(client),
        "gateway": "mock",
        "gateway_method_id": "pm_valid",
    }
    bad_last4 = client.post(
        "/api/v1/payment-methods", json={**base, "last4": "12"}
    )
    assert bad_last4.status_code == 422
    bad_month = client.post(
        "/api/v1/payment-methods",
        json={**base, "exp_month": 13, "exp_year": 2030},
    )
    assert bad_month.status_code == 422
    bad_year = client.post(
        "/api/v1/payment-methods",
        json={**base, "exp_month": 12, "exp_year": 1999},
    )
    assert bad_year.status_code == 422
    half_expiry = client.post(
        "/api/v1/payment-methods", json={**base, "exp_month": 12}
    )
    assert half_expiry.status_code == 400
    bad_gateway = client.post(
        "/api/v1/payment-methods", json={**base, "gateway": "paypal"}
    )
    assert bad_gateway.status_code == 422
    missing_owner = client.post(
        "/api/v1/payment-methods",
        json={"gateway": "mock", "gateway_method_id": "pm_no_customer"},
    )
    assert missing_owner.status_code == 400
    # Re-attaching the same token for the same customer revives/updates it
    # instead of duplicating the row.
    first = _attach_method(client, token="pm_valid", make_default=False)
    second = _attach_method(client, token="pm_valid", make_default=True)
    assert first["id"] == second["id"]
    assert second["is_default"] is True


def test_auto_charge_is_idempotent_per_attempt(client: TestClient) -> None:
    _login(client, ADMIN)
    _attach_method(client, token="pm_ok")
    sub = _subscribe(client, _catalog(client, amount=30_000, tax=False))
    invoice_id = uuid.UUID(_invoice(client, sub["id"])["id"])

    session = get_session_factory()()
    try:
        # The invoice is already paid; a second attempt finds nothing to do.
        assert PaymentService(session).auto_charge_invoice(invoice_id) is None
        session.commit()
    finally:
        session.close()

    count = len(_session_rows(Payment, Payment.invoice_id == invoice_id))
    assert count == 1


# --------------------------------------------------------------------------- #
# Workstream 2: analytics and cancellation retention
# --------------------------------------------------------------------------- #


def test_mrr_movement_arr_and_cohorts(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client, amount=100_000, tax=False)
    _subscribe(client, catalog)
    _subscribe(client, _catalog(client, amount=100_000, tax=False))

    movement = client.get("/api/v1/admin/analytics/mrr-movement")
    assert movement.status_code == 200, movement.text
    body = movement.json()
    row = next(r for r in body["movement_by_currency"] if r["currency"] == "INR")
    assert row["ending_mrr_minor"] == 200_000
    assert row["new_mrr_minor"] == 200_000
    assert row["starting_mrr_minor"] == 0
    assert row["net_new_mrr_minor"] == 200_000
    arr = next(r for r in body["arr_by_currency"] if r["currency"] == "INR")
    assert arr["amount_minor"] == 2_400_000

    cohorts = client.get("/api/v1/admin/analytics/cohorts")
    assert cohorts.status_code == 200, cohorts.text
    matrix = cohorts.json()["cohorts"]
    assert len(matrix) == 1
    assert matrix[0]["cohort_size"] == 2
    assert matrix[0]["months"][0]["logo_retention_bps"] == 10_000


def test_cancellation_records_reason_and_pause_save(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client, amount=20_000, tax=False)
    paused_sub = _subscribe(client, catalog)
    canceled_sub = _subscribe(client, _catalog(client, amount=20_000, tax=False))

    saved = client.post(
        f"/api/v1/subscriptions/{paused_sub['id']}/cancellation",
        json={
            "reason": "too_expensive",
            "feedback": "budget review",
            "accept_save_action": True,
        },
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["applied"] is True
    assert saved.json()["canceled"] is False
    assert saved.json()["save_action"] == "pause_one_month"

    left = client.post(
        f"/api/v1/subscriptions/{canceled_sub['id']}/cancellation",
        json={"reason": "missing_features"},
    )
    assert left.status_code == 201, left.text
    assert left.json()["applied"] is False
    assert left.json()["canceled"] is True

    paused = _session_rows(Subscription, Subscription.id == uuid.UUID(paused_sub["id"]))
    assert paused[0].status == SubscriptionStatus.paused
    scheduled = _session_rows(
        Subscription, Subscription.id == uuid.UUID(canceled_sub["id"])
    )
    assert scheduled[0].cancel_at_period_end is True

    feedback = client.get(
        f"/api/v1/subscriptions/{paused_sub['id']}/cancellation-feedback"
    )
    assert feedback.status_code == 200
    assert len(feedback.json()) == 1
    assert feedback.json()[0]["reason"] == "too_expensive"


# --------------------------------------------------------------------------- #
# Workstream 3: credit notes and revenue recognition
# --------------------------------------------------------------------------- #


def test_credit_note_breakdown_and_deterministic_pdf(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client, amount=100_000, tax=True)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])
    assert invoice["total_minor"] == 118_000
    _pay(client, invoice)

    refunded = client.post(
        f"/api/v1/invoices/{invoice['id']}/refunds",
        json={"amount_minor": 59_000, "reason": "goodwill"},
    )
    assert refunded.status_code == 201, refunded.text
    note = refunded.json()[0]
    assert note["number"].startswith("CN-")
    assert note["subtotal_minor"] + note["tax_minor"] == 59_000
    assert note["tax_minor"] == 9_000
    assert len(note["lines"]) == len(invoice["line_items"]) == 1
    line = note["lines"][0]
    assert line["amount_minor"] + line["tax_minor"] == 59_000

    first = client.get(f"/api/v1/refunds/{note['id']}/credit-note.pdf")
    second = client.get(f"/api/v1/refunds/{note['id']}/credit-note.pdf")
    assert first.status_code == 200, first.text
    assert first.content == second.content  # deterministic bytes
    assert first.content.startswith(b"%PDF")
    assert note["number"] in first.headers["content-disposition"]

    # The document is frozen at the database level, like an invoice.
    session = get_session_factory()()
    try:
        with pytest.raises(DBAPIError):
            session.execute(
                update(Refund)
                .where(Refund.id == uuid.UUID(note["id"]))
                .values(reason="rewritten")
            )
            session.flush()
    finally:
        session.rollback()
        session.close()


def test_annual_invoice_creates_straight_line_schedule(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client, unit="year", amount=1_200_000, tax=False)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])
    _pay(client, invoice)

    entries = _session_rows(
        RevenueScheduleEntry,
        RevenueScheduleEntry.invoice_id == uuid.UUID(invoice["id"]),
    )
    assert len(entries) > 1
    assert sum(e.recognized_minor for e in entries) == 1_200_000
    assert entries[-1].deferred_minor == 0
    assert all(e.total_contract_minor == 1_200_000 for e in entries)

    report = client.get("/api/v1/admin/analytics/revenue-recognition")
    assert report.status_code == 200, report.text
    row = next(
        r for r in report.json()["by_currency"] if r["currency"] == "INR"
    )
    assert row["cash_collected_minor"] == 1_200_000
    assert row["recognized_minor"] + row["deferred_balance_minor"] == 1_200_000
    assert row["deferred_balance_minor"] > 0

    csv_resp = client.get("/api/v1/admin/analytics/revenue-recognition.csv")
    assert csv_resp.status_code == 200
    assert "cash_collected_minor" in csv_resp.text
    assert "INR" in csv_resp.text


def test_full_refund_reverses_recognition(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client, unit="year", amount=600_000, tax=False)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])
    _pay(client, invoice)

    refunded = client.post(
        f"/api/v1/invoices/{invoice['id']}/refunds",
        json={"amount_minor": 600_000, "reason": "cancelled"},
    )
    assert refunded.status_code == 201, refunded.text
    entries = _session_rows(
        RevenueScheduleEntry,
        RevenueScheduleEntry.invoice_id == uuid.UUID(invoice["id"]),
    )
    assert entries == []


# --------------------------------------------------------------------------- #
# Workstream 4: security, pagination, audit
# --------------------------------------------------------------------------- #


def test_csrf_blocks_cross_site_cookie_post(client: TestClient) -> None:
    _login(client, ADMIN)
    allowed = get_settings().cors_origins[0] if get_settings().cors_origins else ""
    cross = client.post(
        "/api/v1/products",
        json={"name": "Cross"},
        headers={"Origin": "https://evil.example"},
    )
    assert cross.status_code == 403
    assert cross.json()["code"] == "csrf_origin_rejected"

    fine = client.post(
        "/api/v1/products",
        json={"name": "Same"},
        headers={"Origin": allowed},
    )
    assert fine.status_code == 201, fine.text


def test_account_lockout_after_repeated_failures(client: TestClient) -> None:
    for _ in range(5):
        bad = client.post(
            "/api/v1/auth/login",
            json={"email": STAFF, "password": "wrong-password"},
        )
        assert bad.status_code == 401
    locked = client.post(
        "/api/v1/auth/login", json={"email": STAFF, "password": PASSWORD}
    )
    assert locked.status_code == 429
    assert "temporarily locked" in locked.text


def test_invoice_keyset_pagination_has_no_gaps_or_duplicates(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    for _ in range(3):
        _subscribe(client, _catalog(client, amount=10_000, tax=False))

    first = client.get("/api/v1/invoices", params={"limit": 2})
    assert first.status_code == 200
    assert len(first.json()) == 2
    cursor = first.headers.get("X-Next-Cursor")
    assert cursor

    second = client.get(
        "/api/v1/invoices", params={"limit": 2, "cursor": cursor}
    )
    assert second.status_code == 200
    seen = [row["id"] for row in first.json()] + [
        row["id"] for row in second.json()
    ]
    assert len(seen) == 3
    assert len(set(seen)) == 3


def test_audit_redacts_user_and_webhook_secrets(client: TestClient) -> None:
    _login(client, ADMIN)
    created = client.post(
        "/api/v1/webhook-endpoints",
        params={"customer_id": _customer_id(client)},
        json={"url": "https://example.com/hook", "events": ["*"]},
    )
    assert created.status_code == 201, created.text
    endpoint_id = created.json()["id"]

    rows = _session_rows(
        AuditLog,
        AuditLog.entity_type == "webhook_endpoints",
        AuditLog.entity_id == endpoint_id,
    )
    assert rows
    after = rows[0].after_state or {}
    assert "secret_encrypted" not in after
    assert "secret_fingerprint" in after

    session = get_session_factory()()
    try:
        customer = session.scalar(select(User).where(User.email == CUSTOMER))
        assert customer is not None
        customer.role = UserRole.staff
        session.commit()
        customer_id = str(customer.id)
    finally:
        session.close()

    user_rows = _session_rows(
        AuditLog,
        AuditLog.entity_type == "users",
        AuditLog.entity_id == customer_id,
    )
    assert user_rows
    state = user_rows[-1].after_state or {}
    assert set(state) == {"id", "role", "is_active"}
    assert state["role"] == "staff"

    session = get_session_factory()()
    try:
        count = session.scalar(
            select(func.count()).select_from(AuditLog).where(
                AuditLog.entity_type == "users",
                AuditLog.entity_id == customer_id,
            )
        )
        assert int(count or 0) >= 1
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Sprint 3 follow-ups: gateway refund path, retention discount, ended subs
# --------------------------------------------------------------------------- #


def test_refund_of_gateway_captured_payment_hits_gateway_with_idempotency(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login(client, ADMIN)
    _attach_method(client, token="pm_ok")
    sub = _subscribe(client, _catalog(client, amount=50_000, tax=False))
    invoice = _invoice(client, sub["id"])
    assert invoice["status"] == "paid"
    payments = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    assert payments[0]["gateway"] == "mock"

    calls: list[dict[str, object]] = []
    mock = MockGateway()

    class _RecordingGateway:
        def refund_payment(self, **kwargs: object):  # type: ignore[no-untyped-def]
            calls.append(kwargs)
            return mock.refund_payment(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(
        "app.services.payment_service.get_gateway",
        lambda name: _RecordingGateway(),
    )
    refunded = client.post(
        f"/api/v1/invoices/{invoice['id']}/refunds",
        json={"amount_minor": 20_000, "reason": "goodwill"},
    )
    assert refunded.status_code == 201, refunded.text
    note = refunded.json()[0]
    assert note["gateway_refund_id"].startswith("mockrefund_")
    assert len(calls) == 1
    assert calls[0]["idempotency_key"] == f"refund:{note['number']}"
    assert calls[0]["gateway_payment_id"] == payments[0]["gateway_payment_id"]
    assert calls[0]["amount_minor"] == 20_000

    # A partial refund keeps the invoice paid and the payment succeeded.
    row = _session_rows(Invoice, Invoice.id == uuid.UUID(invoice["id"]))[0]
    assert row.status == "paid"
    payment_row = _session_rows(
        Payment, Payment.id == uuid.UUID(payments[0]["id"])
    )[0]
    assert payment_row.status.value == "succeeded"


def test_gateway_refund_failure_rolls_back_the_credit_note(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login(client, ADMIN)
    _attach_method(client, token="pm_ok")
    sub = _subscribe(client, _catalog(client, amount=50_000, tax=False))
    invoice = _invoice(client, sub["id"])
    assert invoice["status"] == "paid"

    class _FailingGateway:
        def refund_payment(self, **kwargs: object) -> None:
            raise GatewayError("gateway is down")

    monkeypatch.setattr(
        "app.services.payment_service.get_gateway",
        lambda name: _FailingGateway(),
    )
    failed = client.post(
        f"/api/v1/invoices/{invoice['id']}/refunds",
        json={"amount_minor": 20_000, "reason": "goodwill"},
    )
    assert failed.status_code == 502
    assert failed.json()["error"]["code"] == "gateway_error"

    invoice_id = uuid.UUID(invoice["id"])
    assert _session_rows(Refund, Refund.invoice_id == invoice_id) == []
    row = _session_rows(Invoice, Invoice.id == invoice_id)[0]
    assert row.status == "paid"
    # No credit-note number was burned by the rolled-back attempt.
    assert client.get(
        "/api/v1/refunds", params={"invoice_id": invoice["id"]}
    ).json() == []


def test_cancellation_retention_discount_is_configurable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login(client, ADMIN)
    sub = _subscribe(client, _catalog(client, amount=50_000, tax=False))
    monkeypatch.setattr(
        "app.services.cancellation.get_settings",
        lambda: SimpleNamespace(
            retention_save_action="retention_discount",
            retention_discount_percent=20,
        ),
    )
    saved = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancellation",
        json={
            "reason": "too_expensive",
            "feedback": "price",
            "accept_save_action": True,
        },
    )
    assert saved.status_code == 201, saved.text
    body = saved.json()
    assert body["save_action"] == "retention_discount"
    assert body["offer_percent"] == 20
    assert body["applied"] is True
    assert body["canceled"] is False

    sub_id = uuid.UUID(sub["id"])
    row = _session_rows(Subscription, Subscription.id == sub_id)[0]
    assert row.status == SubscriptionStatus.active
    assert row.discount_id is not None
    discount = _session_rows(Discount, Discount.id == row.discount_id)[0]
    assert discount.code == f"SAVE-{row.number}"
    assert discount.value == 2000  # 20% in basis points
    assert discount.type.value == "percent"

    # A second save reuses the same SAVE discount instead of duplicating it.
    again = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancellation",
        json={"reason": "too_expensive", "accept_save_action": True},
    )
    assert again.status_code == 201
    row_after = _session_rows(Subscription, Subscription.id == sub_id)[0]
    assert row_after.discount_id == row.discount_id
    discounts = _session_rows(Discount, Discount.code == discount.code)
    assert len(discounts) == 1


def test_cancellation_rejects_already_ended_subscription(client: TestClient) -> None:
    _login(client, ADMIN)
    sub = _subscribe(client, _catalog(client, amount=10_000, tax=False))
    # Cancel at period end, then end it outright to reach the terminal state.
    first = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancellation",
        json={"reason": "other"},
    )
    assert first.status_code == 201
    session = get_session_factory()()
    try:
        row = session.get(Subscription, uuid.UUID(sub["id"]))
        assert row is not None
        row.status = SubscriptionStatus.canceled
        session.commit()
    finally:
        session.close()
    ended = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancellation",
        json={"reason": "other"},
    )
    assert ended.status_code == 400
    assert "already ended" in ended.text

    # The rejected attempt never wrote a second feedback row.
    listed = client.get(
        f"/api/v1/subscriptions/{sub['id']}/cancellation-feedback"
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 1
