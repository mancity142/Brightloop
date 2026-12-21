"""Deterministic 10,000-subscription scale seed (Sprint 3).

Builds a volume dataset specifically for the ``< 2s`` p95 SLA proof:

- exactly ``--subscriptions`` customers and subscriptions (default 10,000),
- two invoices per subscription (20,000 invoices, 20,000 lines) with a mix of
  paid, open (some overdue for AR ageing) and void,
- a succeeded payment for every paid invoice,
- a small catalog (products, plans, prices, one tax rate).

Everything is inserted in chunks through SQLAlchemy ``insert()`` so the seed
itself is fast and deterministic given the same ``--seed`` value. Run it only
against a disposable scale database; it refuses ``APP_ENV=production`` and
asks for ``--yes`` against a database whose name contains ``test``.

Usage (from ``backend/``)::

    uv run python -m app.scripts.seed_scale --subscriptions 10000
    uv run python -m app.scripts.benchmark_scale --runs 20
"""

from __future__ import annotations

import argparse
import random
import sys
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import create_engine, func, insert, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.money import round_half_up
from app.core.security import hash_password
from app.models.catalog import IntervalUnit, Plan, Price, Product, TaxRate
from app.models.invoices import DocumentCounter, Invoice, InvoiceLineItem
from app.models.payments import Payment
from app.models.subscriptions import Subscription
from app.models.user import User, UserRole

SEED_PASSWORD = "Str0ng!Pass"
_CHUNK = 2_000


def _batches(rows: list[dict[str, Any]], size: int = _CHUNK) -> Iterator[list[dict[str, Any]]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


def _bulk_insert(session: Session, model: type, rows: list[dict[str, Any]]) -> None:
    for chunk in _batches(rows):
        session.execute(insert(model), chunk)


def run_scale_seed(
    session: Session,
    *,
    subscriptions: int = 10_000,
    rng_seed: int = 42,
    now: datetime | None = None,
) -> dict[str, int]:
    """Insert the scale dataset; the caller owns the transaction."""
    if subscriptions < 1:
        raise ValueError("subscriptions must be positive")
    now = now or datetime.now(UTC)
    rng = random.Random(rng_seed)
    started = time.perf_counter()

    # -- users (staff + one customer per subscription) ----------------------
    password_hash = hash_password(SEED_PASSWORD)
    user_rows: list[dict[str, Any]] = [
        {
            "id": uuid.uuid4(),
            "email": "scale-admin@example.com",
            "password_hash": password_hash,
            "full_name": "Scale Admin",
            "role": UserRole.admin.value,
            "is_active": True,
        },
        {
            "id": uuid.uuid4(),
            "email": "scale-staff@example.com",
            "password_hash": password_hash,
            "full_name": "Scale Staff",
            "role": UserRole.staff.value,
            "is_active": True,
        },
    ]
    for i in range(subscriptions):
        user_rows.append(
            {
                "id": uuid.uuid4(),
                "email": f"scale-cust-{i:06d}@example.com",
                "password_hash": password_hash,
                "full_name": f"Scale Customer {i:06d}",
                "role": UserRole.customer.value,
                "is_active": True,
            }
        )
    _bulk_insert(session, User, user_rows)
    customer_ids = [row["id"] for row in user_rows[2:]]

    # -- small catalog -------------------------------------------------------
    product = Product(name="Scale Suite", description="Scale seed product")
    session.add(product)
    session.flush()
    tier_amounts = [("Starter", 499_00), ("Pro", 999_00), ("Scale", 2_999_00)]
    plans: list[tuple[Plan, Price, Price]] = []
    for name, monthly_minor in tier_amounts:
        for unit, multiplier, label in (
            (IntervalUnit.month, 1, "month"),
            (IntervalUnit.year, 10, "year"),
        ):
            plan = Plan(
                id=uuid.uuid4(),
                product_id=product.id,
                name=f"{name} {label}",
                status="active",
                interval_unit=unit,
                interval_count=1,
                trial_days=0,
            )
            price_inr = Price(
                plan_id=plan.id,
                currency="INR",
                unit_amount_minor=monthly_minor * multiplier,
            )
            price_usd = Price(
                plan_id=plan.id,
                currency="USD",
                unit_amount_minor=(monthly_minor // 5) * multiplier,
            )
            session.add_all([plan, price_inr, price_usd])
            plans.append((plan, price_inr, price_usd))
    gst = TaxRate(
        name="GST 18% (scale seed)",
        basis_points=1800,
        jurisdiction="IN",
        is_default=True,
    )
    session.add(gst)
    session.flush()

    # -- subscriptions (one per customer) -----------------------------------
    sub_rows: list[dict[str, Any]] = []
    for idx, customer_id in enumerate(customer_ids):
        plan, price_inr, price_usd = plans[rng.randrange(len(plans))]
        use_inr = rng.random() < 0.7
        currency, price = ("INR", price_inr) if use_inr else ("USD", price_usd)
        quantity = rng.choice([1, 1, 1, 2, 3])
        created_at = now - timedelta(days=rng.uniform(1, 360))
        if rng.random() < 0.78:
            status = "active"
            period_start = now - timedelta(days=rng.uniform(1, 25))
            period_end = now + timedelta(days=rng.uniform(1, 45))
            canceled_at = None
        elif rng.random() < 0.55:
            status = "past_due"
            period_start = now - timedelta(days=40)
            period_end = now - timedelta(days=10)
            canceled_at = None
        else:
            status = "canceled"
            period_start = created_at
            period_end = created_at + timedelta(days=30)
            canceled_at = now - timedelta(days=rng.uniform(1, 60))
        sub_rows.append(
            {
                "id": uuid.uuid4(),
                "number": f"SUB-{idx + 1:06d}",
                "customer_id": customer_id,
                "plan_id": plan.id,
                "price_id": price.id,
                "tax_rate_id": gst.id if use_inr else None,
                "discount_id": None,
                "quote_id": None,
                "quantity": quantity,
                "currency": currency,
                "unit_amount_minor": price.unit_amount_minor,
                "status": status,
                "current_period_start": period_start,
                "current_period_end": period_end,
                "canceled_at": canceled_at,
                "created_at": created_at,
                "updated_at": created_at,
            }
        )
    _bulk_insert(session, Subscription, sub_rows)

    # -- two invoices per subscription --------------------------------------
    plan_days = {plan.id: 365 if plan.interval_unit is IntervalUnit.year else 30
                 for plan, _, _ in plans}
    invoice_rows: list[dict[str, Any]] = []
    line_rows: list[dict[str, Any]] = []
    payment_rows: list[dict[str, Any]] = []
    payment_seq = 0
    invoice_seq = 0

    for sub in sub_rows:
        days = plan_days[sub["plan_id"]]
        subtotal = sub["unit_amount_minor"] * sub["quantity"]
        tax_minor = (
            round_half_up(subtotal, gst.basis_points)
            if sub["tax_rate_id"] is not None
            else 0
        )
        total = subtotal + tax_minor
        for period_index in range(2):
            invoice_seq += 1
            if period_index == 0:
                # Historical, usually settled.
                issued_at = now - timedelta(days=days + rng.uniform(1, 20))
                status = "paid" if rng.random() < 0.92 else "void"
            else:
                # Current period: a realistic AR mix with overdue exposure.
                issued_at = now - timedelta(days=rng.uniform(0, 75))
                roll = rng.random()
                if roll < 0.64:
                    status = "paid"
                elif roll < 0.94:
                    status = "open"
                else:
                    status = "void"
            due_date = issued_at + timedelta(days=7)
            period_end = issued_at + timedelta(days=days)
            paid_at = None
            voided_at = None
            amount_paid = 0
            if status == "paid":
                amount_paid = total
                paid_at = issued_at + timedelta(days=rng.uniform(0.2, 3))
                payment_seq += 1
                payment_rows.append(
                    {
                        "id": uuid.uuid4(),
                        "invoice_id": None,  # filled after invoice id is known
                        "customer_id": sub["customer_id"],
                        "gateway": "mock",
                        "gateway_payment_id": f"scale_pay_{payment_seq:09d}",
                        "amount_minor": total,
                        "currency": sub["currency"],
                        "status": "succeeded",
                        "note": "Scale seed payment",
                        "created_by_id": None,
                        "created_at": paid_at,
                        "succeeded_at": paid_at,
                    }
                )
            elif status == "void":
                voided_at = issued_at + timedelta(days=1)

            invoice_id = uuid.uuid4()
            if payment_rows and payment_rows[-1]["invoice_id"] is None and status == "paid":
                payment_rows[-1]["invoice_id"] = invoice_id
            invoice_rows.append(
                {
                    "id": invoice_id,
                    "number": f"SINV-{invoice_seq:06d}",
                    "subscription_id": sub["id"],
                    "customer_id": sub["customer_id"],
                    "currency": sub["currency"],
                    "period_start": issued_at,
                    "period_end": period_end,
                    "subtotal_minor": subtotal,
                    "discount_minor": 0,
                    "tax_minor": tax_minor,
                    "total_minor": total,
                    "amount_paid_minor": amount_paid,
                    "status": status,
                    "kind": "subscription",
                    "issued_at": issued_at,
                    "due_date": due_date,
                    "paid_at": paid_at,
                    "voided_at": voided_at,
                    "created_at": issued_at,
                    "updated_at": issued_at,
                }
            )
            line_rows.append(
                {
                    "id": uuid.uuid4(),
                    "invoice_id": invoice_id,
                    "description": "Scale seed billing period",
                    "quantity": sub["quantity"],
                    "unit_amount_minor": sub["unit_amount_minor"],
                    "amount_minor": subtotal,
                }
            )

    _bulk_insert(session, Invoice, invoice_rows)
    _bulk_insert(session, InvoiceLineItem, line_rows)
    _bulk_insert(session, Payment, payment_rows)
    session.add(DocumentCounter(name="invoice", value=invoice_seq))
    session.flush()

    elapsed = time.perf_counter() - started
    counts = {
        "users": len(user_rows),
        "plans": len(plans),
        "subscriptions": len(sub_rows),
        "invoices": len(invoice_rows),
        "invoice_line_items": len(line_rows),
        "payments": len(payment_rows),
    }
    counts["total_rows"] = sum(counts.values())
    print(f"Scale seed complete in {elapsed:.1f}s: {counts}")
    return counts


def _wipe(session: Session) -> None:
    from sqlalchemy import delete

    for model in (
        Payment,
        InvoiceLineItem,
        Invoice,
        DocumentCounter,
        Subscription,
        Price,
        Plan,
        Product,
        TaxRate,
        User,
    ):
        session.execute(delete(model))
    session.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed 10k-subscription scale dataset.")
    parser.add_argument("--subscriptions", type=int, default=10_000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--db-url", default=None, help="Override DATABASE_URL")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm seeding a database whose name contains 'test'.",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    if settings.app_env == "production":
        print("Refusing to seed a production environment.")
        return 2
    db_url = args.db_url or str(settings.database_url)
    database_name = db_url.rsplit("/", 1)[-1].split("?", 1)[0].lower()
    if "test" in database_name and not args.yes:
        print("Refusing to seed a test database without --yes.")
        return 2

    engine = create_engine(db_url, future=True)
    try:
        with Session(engine) as session:
            existing = int(
                session.scalar(select(func.count()).select_from(Subscription)) or 0
            )
            if existing:
                _wipe(session)
                session.commit()
            counts = run_scale_seed(
                session, subscriptions=args.subscriptions, rng_seed=args.seed
            )
            session.commit()
            print(f"Committed row counts: {counts}")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
