"""Phase 9 tests: bulk seed correctness, performance indexes, CLI guards."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

import app.scripts.seed as seed_module
from app.models.invoices import DocumentCounter, Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User
from app.services.ledger_invariants import check_ledger_invariants

EXPECTED_INDEXES = {
    "ix_invoices_customer_issued",
    "ix_invoices_open_due",
    "ix_payments_status_succeeded",
    "ix_subscriptions_customer_created",
    "ix_subscriptions_active_period_end",
    "ix_quotes_customer_created",
}


def test_performance_indexes_exist(client: TestClient, db_session) -> None:
    names = set(
        db_session.execute(
            text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        ).scalars().all()
    )
    missing = EXPECTED_INDEXES - names
    assert not missing, f"missing indexes: {sorted(missing)}"


def test_seed_small_dataset(client: TestClient, db_session) -> None:
    counts = seed_module.run_seed(db_session, target_rows=3_000, rng_seed=42)
    db_session.commit()

    # Returned counts must match the database exactly.
    assert counts["users"] == db_session.scalar(select(func.count()).select_from(User))
    assert counts["invoices"] == db_session.scalar(
        select(func.count()).select_from(Invoice)
    )
    assert counts["subscriptions"] == db_session.scalar(
        select(func.count()).select_from(Subscription)
    )
    assert counts["payments"] == db_session.scalar(
        select(func.count()).select_from(Payment)
    )
    assert counts["total_rows"] == sum(
        v for k, v in counts.items() if k != "total_rows"
    )

    # Composition: 2 staff users + one per customer; a line item per invoice.
    assert counts["users"] == 2 + max(50, 3_000 // 50)
    assert counts["invoice_line_items"] == counts["invoices"]
    assert counts["quotes"] == max(50, 3_000 // 50) * 4

    # Document counter advanced to the invoice count.
    assert db_session.get(DocumentCounter, "invoice").value == counts["invoices"]

    # Unique invoice numbers, dense 1..N.
    numbers = set(db_session.scalars(select(Invoice.number)).all())
    assert len(numbers) == counts["invoices"]
    assert f"INV-{counts['invoices']:06d}" in numbers


def test_seed_amount_invariants(client: TestClient, db_session) -> None:
    seed_module.run_seed(db_session, target_rows=2_000, rng_seed=7)
    db_session.commit()

    invoices = db_session.scalars(select(Invoice)).all()
    assert invoices
    for inv in invoices[:200]:
        assert (
            inv.total_minor
            == inv.subtotal_minor - inv.discount_minor + inv.tax_minor
        )
        assert inv.total_minor >= 0

    # Succeeded payments pay an invoice in full; pending/failed leave it open.
    payments = db_session.scalars(select(Payment)).all()
    invoice_by_id = {inv.id: inv for inv in invoices}
    seen_invoice_ids: set[UUID] = set()
    for p in payments:
        assert p.invoice_id in invoice_by_id
        if p.status == PaymentStatus.succeeded:
            seen_invoice_ids.add(p.invoice_id)
            inv = invoice_by_id[p.invoice_id]
            assert inv.amount_paid_minor == inv.total_minor
            assert p.amount_minor == inv.total_minor
        else:
            inv = invoice_by_id[p.invoice_id]
            assert inv.amount_paid_minor == 0
    # No invoice is paid by two succeeded payments.
    assert len(seen_invoice_ids) == db_session.scalar(
        select(func.count())
        .select_from(Payment)
        .where(Payment.status == PaymentStatus.succeeded)
    )


def test_seed_status_consistency(client: TestClient, db_session) -> None:
    seed_module.run_seed(db_session, target_rows=2_000, rng_seed=3)
    db_session.commit()

    # Every past_due subscription has an open overdue invoice...
    past_due = db_session.scalars(
        select(Subscription).where(Subscription.status == SubscriptionStatus.past_due)
    ).all()
    for sub in past_due:
        assert (
            db_session.scalar(
                select(func.count())
                .select_from(Invoice)
                .where(
                    Invoice.subscription_id == sub.id,
                    Invoice.status == InvoiceStatus.open,
                    Invoice.due_date <= func.now(),
                )
            )
            >= 1
        )

    # ...and no active subscription's LATEST invoice is open+overdue (that
    # would make it past_due). Older open invoices may still exist.
    active_ids = db_session.scalars(
        select(Subscription.id).where(Subscription.status == SubscriptionStatus.active)
    ).all()
    for sub_id in active_ids:
        latest = db_session.scalar(
            select(Invoice)
            .where(
                Invoice.subscription_id == sub_id,
                Invoice.status != InvoiceStatus.void,
            )
            .order_by(Invoice.issued_at.desc())
            .limit(1)
        )
        if latest is not None:
            assert not (
                latest.status == InvoiceStatus.open and latest.due_date <= func.now()
            )

    # Void invoices never carry payments.
    void_ids = db_session.scalars(
        select(Invoice.id).where(Invoice.status == InvoiceStatus.void)
    ).all()
    if void_ids:
        assert (
            db_session.scalar(
                select(func.count())
                .select_from(Payment)
                .where(Payment.invoice_id.in_(void_ids))
            )
            == 0
        )


def test_seed_deterministic_composition(client: TestClient, db_session) -> None:
    """Same parameters -> same returned counts and invoice totals (shape)."""
    counts_a = seed_module.run_seed(db_session, target_rows=1_500, rng_seed=42)
    totals_a = sorted(
        db_session.scalars(select(Invoice.total_minor)).all()
    )
    db_session.rollback()

    counts_b = seed_module.run_seed(db_session, target_rows=1_500, rng_seed=42)
    totals_b = sorted(
        db_session.scalars(select(Invoice.total_minor)).all()
    )
    db_session.rollback()

    assert counts_a == counts_b
    assert totals_a == totals_b


def test_seed_ledger_invariants_hold(client: TestClient, db_session) -> None:
    """The seeded ledger must satisfy the Phase 56 accounting invariants.

    Phase 60's restore drill runs the same reconciliation against a restored
    copy; a seed that creates ``canceled`` subscriptions without
    ``canceled_at`` would make a healthy drill fail.
    """
    seed_module.run_seed(db_session, target_rows=2_000, rng_seed=11)
    db_session.commit()

    counts = check_ledger_invariants(db_session)
    assert counts["total"] == 0, counts


def test_seed_cli_refuses_test_db_without_yes(monkeypatch) -> None:
    monkeypatch.setattr(
        seed_module, "get_settings", lambda: SimpleNamespace(app_env="test")
    )
    assert (
        seed_module.main(
            ["--rows", "100", "--db-url", "postgresql+psycopg://u:p@localhost/db_test"]
        )
        == 2
    )
    # With --yes the guard passes and the script attempts to connect (which
    # fails here because that database does not exist in the test run).
    from sqlalchemy.exc import OperationalError

    with pytest.raises(OperationalError):
        seed_module.main(
            [
                "--rows",
                "100",
                "--db-url",
                "postgresql+psycopg://u:p@localhost/db_test",
                "--yes",
            ]
        )


def test_seed_cli_refuses_production(monkeypatch) -> None:
    monkeypatch.setattr(
        seed_module, "get_settings", lambda: SimpleNamespace(app_env="production")
    )
    assert seed_module.main(["--rows", "100"]) == 2


def test_seed_ids_are_uuids(client: TestClient, db_session) -> None:
    """Subscription ids are proper UUIDs (safe joins at 100k rows)."""
    seed_module.run_seed(db_session, target_rows=1_000, rng_seed=1)
    for sub_id in db_session.scalars(select(Subscription.id)).all():
        assert isinstance(sub_id, uuid.UUID)
