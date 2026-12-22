"""Stage D Phase 27 tests: the dunning ladder.

Integration tests against the real app + Postgres: overdue invoice ->
reminder -> reminder -> final notice -> suspension (subscription expired),
plus recovery (payment mid-ladder), idempotent re-runs, and the admin API.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
from app.models.invoices import Invoice
from app.models.payments import Payment, PaymentStatus
from app.services.declines import classify_decline
from app.services.dunning import DUNNING_LOCK_KEY, parse_schedule, run_dunning_ladder

ADMIN = "admin@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_dunning_users")


@pytest.fixture()
def _seed_dunning_users(client: TestClient) -> None:
    from app.core.security import hash_password
    from app.models.user import User, UserRole

    factory = get_session_factory()
    session = factory()
    try:
        session.add_all(
            [
                User(email=ADMIN, password_hash=hash_password(PASSWORD),
                     full_name="Admin", role=UserRole.admin),
                User(email=CUSTOMER, password_hash=hash_password(PASSWORD),
                     full_name="Customer", role=UserRole.customer),
            ]
        )
        session.commit()
    finally:
        session.close()


def _login(client: TestClient, email: str) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert resp.status_code == 200


def _create_subscription(client: TestClient) -> dict:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Dun Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Dun Pro", "interval_unit": "month"},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "USD", "unit_amount_minor": 499_00},
    ).json()
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": next(
                u
                for u in client.get("/api/v1/admin/users").json()
                if u["email"] == CUSTOMER
            )["id"],
            "plan_id": plan["id"],
            "price_id": price["id"],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_priced_subscription(client: TestClient, *, unit: int = 25) -> dict:
    """A subscription whose plan already has a usage price (Phase 76)."""
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Dun Metered"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Dun Metered Pro", "interval_unit": "month"},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "USD", "unit_amount_minor": 499_00},
    ).json()
    created = client.post(
        f"/api/v1/plans/{plan['id']}/usage-prices",
        json={
            "currency": "USD",
            "metric_key": "api.calls",
            "unit_amount_minor": unit,
            "included_quantity": 0,
        },
    )
    assert created.status_code == 201, created.text
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": next(
                u
                for u in client.get("/api/v1/admin/users").json()
                if u["email"] == CUSTOMER
            )["id"],
            "plan_id": plan["id"],
            "price_id": price["id"],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _invoice(client: TestClient, sub_id: str) -> dict:
    invoices = client.get(
        "/api/v1/invoices", params={"subscription_id": sub_id}
    ).json()
    assert len(invoices) == 1
    return invoices[0]


def _overdue(days: int) -> datetime:
    """A due date ``days`` in the past."""
    return datetime.now(UTC) - timedelta(days=days)


def _set_due_date(invoice_id: str, due: datetime) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        db_invoice = session.get(Invoice, __import__("uuid").UUID(invoice_id))
        assert db_invoice is not None
        db_invoice.due_date = due
        session.commit()
    finally:
        session.close()


def _run_ladder(sender=None) -> dict:
    """Run the ladder, then drain the outbox it filled (Phase 47)."""
    from app.services.email import InMemoryEmailSender
    from app.services.outbox import drain_outbox

    factory = get_session_factory()
    session = factory()
    try:
        stats = run_dunning_ladder(session)
        session.commit()
        drain_outbox(session, sender or InMemoryEmailSender())
        return stats
    finally:
        session.close()


def _attempts(client: TestClient, invoice_id: str) -> list[dict]:
    resp = client.get(
        "/api/v1/admin/dunning/attempts", params={"invoice_id": invoice_id}
    )
    assert resp.status_code == 200
    return resp.json()


def _subscription_status(client: TestClient, sub_id: str) -> str:
    return client.get(f"/api/v1/subscriptions/{sub_id}").json()["status"]


def _add_decline(
    sub: dict, invoice: dict, code: str, *, message: str | None = None
) -> None:
    """Record a failed gateway attempt with a reason, before the ladder runs."""
    factory = get_session_factory()
    session = factory()
    try:
        session.add(
            Payment(
                invoice_id=uuid.UUID(invoice["id"]),
                customer_id=uuid.UUID(sub["customer_id"]),
                gateway="mock",
                gateway_payment_id=f"decline-{uuid.uuid4()}",
                amount_minor=int(invoice["total_minor"]),
                currency=str(invoice["currency"]),
                status=PaymentStatus.failed,
                decline_code=code,
                decline_class=classify_decline(code, message),
                decline_message=message,
                created_at=datetime.now(UTC) - timedelta(hours=1),
            )
        )
        session.commit()
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Schedule parsing
# --------------------------------------------------------------------------- #


def test_parse_schedule_valid_and_invalid() -> None:
    assert parse_schedule("0,3,7,10") == [0, 3, 7, 10]
    assert parse_schedule(" 1, 2 ") == [1, 2]
    with pytest.raises(Exception, match="strictly increasing"):
        parse_schedule("3,1")
    with pytest.raises(Exception, match="non-integer"):
        parse_schedule("a,b")
    with pytest.raises(Exception, match="empty"):
        parse_schedule("")


# --------------------------------------------------------------------------- #
# The full ladder
# --------------------------------------------------------------------------- #


def test_full_ladder_through_suspension(
    client: TestClient, email_sender
) -> None:
    sub = _create_subscription(client)
    invoice = _invoice(client, sub["id"])
    # Due 10 days ago: every step of the default 0,3,7,10 schedule is due.
    _set_due_date(invoice["id"], _overdue(10))

    stats = _run_ladder(email_sender)
    assert stats == {
        "reminders_sent": 2,
        "final_notices": 1,
        "suspensions": 1,
        "emails_queued": 4,
        "usage_invoices": 0,
        "usage_charges": 0,
        "skipped_locked": 0,
        "holdout_skipped": 0,
        # Sprint 3: active recovery counters (no saved method on this customer).
        "auto_charged": 0,
        "auto_declined": 0,
    }
    assert _subscription_status(client, sub["id"]) == "expired"

    attempts = _attempts(client, invoice["id"])
    assert len(attempts) == 4
    assert sorted(a["attempt_number"] for a in attempts) == [1, 2, 3, 4]
    assert {a["kind"] for a in attempts} == {
        "reminder", "final_notice", "suspend"
    }
    assert all(a["email_queued"] for a in attempts)

    subjects = [m["subject"] for m in email_sender.sent]
    assert any("Payment reminder" in s for s in subjects)
    assert any("Final notice" in s for s in subjects)
    assert any("suspended" in s for s in subjects)

    # The suspension notice must not promise something the system does not
    # do: `expired` is terminal and settling the invoice does not reactivate
    # it (Phase 49 consistency review).
    suspension = next(m for m in email_sender.sent if "suspended" in m["subject"])
    assert "reactivate" not in suspension["body"].lower()
    assert "does not restart" in suspension["body"]


def test_suspension_bills_open_usage_before_expiring(
    client: TestClient, email_sender
) -> None:
    """Phase 76: service-close must not swallow metered usage.

    The subscription becomes terminal (``expired``) inside the ladder, so a
    later billing cycle would never pick its open usage segment up.
    """
    sub = _create_priced_subscription(client, unit=25)
    invoice = _invoice(client, sub["id"])
    _login(client, ADMIN)
    recorded = client.post(
        f"/api/v1/subscriptions/{sub['id']}/usage",
        json={
            "samples": [
                {
                    "metric_key": "api.calls",
                    "quantity": 4,
                    "occurred_at": sub["current_period_start"],
                }
            ]
        },
    )
    assert recorded.status_code == 200, recorded.text

    _set_due_date(invoice["id"], _overdue(10))
    stats = _run_ladder(email_sender)
    assert stats["suspensions"] == 1
    assert stats["usage_invoices"] == 1
    assert stats["usage_charges"] == 1
    assert _subscription_status(client, sub["id"]) == "expired"

    _login(client, ADMIN)
    usage = [
        inv
        for inv in client.get(
            "/api/v1/invoices", params={"subscription_id": sub["id"]}
        ).json()
        if inv["kind"] == "usage"
    ]
    assert len(usage) == 1
    assert usage[0]["subtotal_minor"] == 4 * 25


def test_ladder_steps_progressively(client: TestClient, email_sender) -> None:
    sub = _create_subscription(client)
    invoice = _invoice(client, sub["id"])

    # 1 day overdue: only the day-0 reminder is due.
    _set_due_date(invoice["id"], _overdue(1))
    stats = _run_ladder(email_sender)
    assert stats["reminders_sent"] == 1
    assert _subscription_status(client, sub["id"]) == "active"
    assert len(_attempts(client, invoice["id"])) == 1

    # Re-run immediately: no duplicates (idempotent).
    stats = _run_ladder(email_sender)
    assert stats["reminders_sent"] == 0
    assert len(_attempts(client, invoice["id"])) == 1

    # 8 days overdue: second reminder + final notice, no suspension yet.
    _set_due_date(invoice["id"], _overdue(8))
    stats = _run_ladder(email_sender)
    assert stats["reminders_sent"] == 1
    assert stats["final_notices"] == 1
    assert stats["suspensions"] == 0
    assert _subscription_status(client, sub["id"]) == "active"

    # 10+ days: suspension.
    _set_due_date(invoice["id"], _overdue(10))
    stats = _run_ladder(email_sender)
    assert stats["suspensions"] == 1
    assert _subscription_status(client, sub["id"]) == "expired"


def test_payment_mid_ladder_stops_collection(
    client: TestClient, email_sender
) -> None:
    sub = _create_subscription(client)
    invoice = _invoice(client, sub["id"])
    _set_due_date(invoice["id"], _overdue(4))  # reminder + reminder due

    stats = _run_ladder(email_sender)
    assert stats["reminders_sent"] == 2

    # Customer pays in full through the API (manual record by staff).
    _login(client, ADMIN)
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"], "note": "settled"},
    )
    assert resp.status_code == 201, resp.text

    # 10 days overdue now - but the invoice is paid; the ladder must not
    # touch it and the subscription must be back to active.
    stats = _run_ladder(email_sender)
    assert stats["suspensions"] == 0
    assert stats["reminders_sent"] == 0
    assert _subscription_status(client, sub["id"]) == "active"
    assert len(_attempts(client, invoice["id"])) == 2


def test_dunning_email_failure_is_retried_not_lost(
    client: TestClient, email_sender
) -> None:
    """A broken sender leaves a queued row with a recorded failure.

    Phase 47: the attempt is always recorded with ``email_queued=true``
    (the email exists durably); the outbox owns delivery and schedules a
    retry instead of losing the notice.
    """
    from sqlalchemy import select

    from app.models.outbox import OutboxEmail, OutboxStatus

    sub = _create_subscription(client)
    invoice = _invoice(client, sub["id"])
    _set_due_date(invoice["id"], _overdue(1))

    class _BrokenSender:
        def send(
            self, to: str, subject: str, body: str, attachment=None
        ) -> None:
            raise OSError("smtp down")

    stats = _run_ladder(_BrokenSender())
    assert stats["emails_queued"] == 1
    attempts = _attempts(client, invoice["id"])
    assert len(attempts) == 1
    assert attempts[0]["email_queued"] is True

    factory = get_session_factory()
    session = factory()
    try:
        # Issuing the subscription also queued (and delivered) its invoice
        # email, so select the dunning notice specifically.
        row = session.scalar(
            select(OutboxEmail).where(OutboxEmail.subject.contains("Payment reminder"))
        )
        assert row is not None
        assert row.status == OutboxStatus.pending  # retry scheduled
        assert row.attempts == 1
        assert row.last_error is not None and "OSError" in row.last_error
        assert row.body != ""  # still deliverable
    finally:
        session.close()


def test_dunning_run_and_list_via_api(client: TestClient) -> None:
    _create_subscription(client)
    _login(client, ADMIN)
    resp = client.post("/api/v1/admin/dunning/run")
    assert resp.status_code == 200
    resp = client.get("/api/v1/admin/dunning/attempts")
    assert resp.status_code == 200
    # No overdue invoices in this test: nothing fired yet.
    assert resp.json() == []


def test_dunning_skips_when_another_run_holds_the_lock(
    client: TestClient, email_sender
) -> None:
    """A concurrent run is a fast no-op, not a unique-constraint crash.

    The lock is transaction-scoped; a second session holding it makes this
    run return without touching the ladder. Releasing it lets the next run
    do the work.
    """
    from sqlalchemy import func, select

    sub = _create_subscription(client)
    invoice = _invoice(client, sub["id"])
    _set_due_date(invoice["id"], _overdue(1))

    holder = get_session_factory()()
    try:
        acquired = holder.scalar(
            select(
                func.pg_try_advisory_xact_lock(
                    func.hashtextextended(DUNNING_LOCK_KEY, 0)
                )
            )
        )
        assert acquired

        session = get_session_factory()()
        try:
            stats = run_dunning_ladder(session)
            assert stats["skipped_locked"] == 1
            assert stats["reminders_sent"] == 0
            session.commit()
        finally:
            session.close()
    finally:
        holder.rollback()
        holder.close()

    # The lock is released: the next run performs the due step.
    stats = _run_ladder(email_sender)
    assert stats["skipped_locked"] == 0
    assert stats["reminders_sent"] == 1
    assert len(_attempts(client, invoice["id"])) == 1


def test_dunning_email_formats_minor_units_without_floats(
    client: TestClient, email_sender
) -> None:
    sub = _create_subscription(client)
    invoice = _invoice(client, sub["id"])
    _set_due_date(invoice["id"], _overdue(1))

    _run_ladder(email_sender)
    reminder = next(
        message
        for message in email_sender.sent
        if "Payment reminder" in message["subject"]
    )
    assert "499.00 USD" in reminder["body"]


# --------------------------------------------------------------------------- #
# Decline-aware notices (Phase 65)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("code", "guidance"),
    [
        ("insufficient_funds", "temporary reason"),
        ("card_declined", "update your payment method"),
        ("stolen_card", "contact support"),
    ],
)
def test_reminder_carries_guidance_for_the_decline_class(
    client: TestClient, email_sender, code: str, guidance: str
) -> None:
    sub = _create_subscription(client)
    invoice = _invoice(client, sub["id"])
    _set_due_date(invoice["id"], _overdue(1))
    _add_decline(sub, invoice, code)

    _run_ladder(email_sender)
    reminder = next(
        message
        for message in email_sender.sent
        if "Payment reminder" in message["subject"]
    )
    assert guidance in reminder["body"]
    # The ladder cadence is unchanged: only the copy is class-aware.
    assert len(_attempts(client, invoice["id"])) == 1


def test_final_notice_carries_guidance_but_suspension_does_not(
    client: TestClient, email_sender
) -> None:
    sub = _create_subscription(client)
    invoice = _invoice(client, sub["id"])
    _set_due_date(invoice["id"], _overdue(10))
    _add_decline(sub, invoice, "card_declined")

    _run_ladder(email_sender)
    final = next(
        message
        for message in email_sender.sent
        if "Final notice" in message["subject"]
    )
    assert "update your payment method" in final["body"]

    # Suspension is about access ending, not a retry: promising a resumption
    # here would contradict the state machine (Phase 49 consistency review).
    suspension = next(
        message
        for message in email_sender.sent
        if "suspended" in message["subject"]
    )
    assert "update your payment method" not in suspension["body"]
    assert "does not restart" in suspension["body"]


def test_decline_notice_counter_is_exposed(
    client: TestClient, email_sender
) -> None:
    from app.core.metrics import render_domain_counters, reset_metrics

    reset_metrics()
    sub = _create_subscription(client)
    invoice = _invoice(client, sub["id"])
    _set_due_date(invoice["id"], _overdue(1))
    _add_decline(sub, invoice, "insufficient_funds")

    _run_ladder(email_sender)
    text = render_domain_counters()
    assert (
        'bl_dunning_decline_notices_total{decline_class="soft",'
        'kind="reminder"} 1'
    ) in text
