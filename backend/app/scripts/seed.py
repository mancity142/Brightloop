"""Deterministic bulk seed for performance work (Phase 9, DECISIONS-020).

Builds a realistic development dataset - users, catalog, subscriptions,
quotes, invoices, line items and payments - sized from a single ``--rows``
budget (default ~100,000 data rows). Distributions come from a seeded RNG,
so two runs with the same parameters produce identical *counts and shapes*;
UUIDs and timestamps still differ between runs.

Honesty rules honored: every monetary value is an integer minor-unit
snapshot consistent with the production billing formulas (half-up rounding,
tax on the discounted subtotal), and the script prints exactly what it
inserted - no invented claims.

Usage (from ``backend/``)::

    uv run python -m app.scripts.seed --rows 100000

Refuses to run when ``APP_ENV=production``; asks for ``--yes`` when pointed
at the test database.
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

from sqlalchemy import create_engine, func, insert, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.money import round_half_up
from app.core.security import hash_password
from app.models.catalog import IntervalUnit, Plan, Price, Product, TaxRate
from app.models.discounts import Discount, DiscountDuration, DiscountType
from app.models.invoices import DocumentCounter, Invoice, InvoiceLineItem
from app.models.payments import Payment
from app.models.quotes import Quote
from app.models.subscriptions import Subscription
from app.models.user import PasswordResetToken, User, UserRole

SEED_PASSWORD = "Str0ng!Pass"
_CHUNK = 2_000

# Status mix for subscriptions without an overdue open invoice.
_STATUS_MIX: list[tuple[str, float]] = [
    ("active", 0.66),
    ("paused", 0.06),
    ("canceled", 0.14),
    ("trialing", 0.06),
    ("expired", 0.08),
]

# Invoice mix over billable subscriptions.
_INVOICE_MIX: list[tuple[str, float]] = [
    ("paid", 0.70),
    ("open", 0.24),
    ("void", 0.06),
]

_UNIT_DAYS = {
    IntervalUnit.month: 30,
    IntervalUnit.week: 7,
    IntervalUnit.year: 365,
}


def _pick(rng: random.Random, mix: list[tuple[str, float]]) -> str:
    roll = rng.random()
    acc = 0.0
    for value, weight in mix:
        acc += weight
        if roll < acc:
            return value
    return mix[-1][0]


def _batches(rows: list[dict[str, Any]], size: int = _CHUNK) -> Iterator[list[dict[str, Any]]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


def _bulk_insert(session: Session, model: type, rows: list[dict[str, Any]]) -> None:
    for chunk in _batches(rows):
        session.execute(insert(model), chunk)


def _seed_catalog(session: Session, rng: random.Random) -> dict[str, Any]:
    """Insert a small catalog; return references used by the data seeder."""
    product = Product(name="Brightloop Suite", description="Seeded product")
    session.add(product)
    session.flush()

    tiers = [
        ("Starter", 499_00, 990),  # (name, INR monthly minor, USD monthly minor)
        ("Pro", 999_00, 1_990),
        ("Scale", 2_999_00, 4_990),
    ]
    plans: list[tuple[Plan, Price, Price]] = []
    for tier_name, inr_monthly, usd_monthly in tiers:
        for unit in (IntervalUnit.month, IntervalUnit.week, IntervalUnit.year):
            plan = Plan(
                id=uuid.uuid4(),
                product_id=product.id,
                name=f"{tier_name} {unit.value}",
                status="active",
                interval_unit=unit,
                interval_count=1,
                trial_days=0,
            )
            if unit is IntervalUnit.month:
                inr_amount, usd_amount = inr_monthly, usd_monthly
            elif unit is IntervalUnit.week:
                inr_amount, usd_amount = inr_monthly // 4, usd_monthly // 4
            else:  # year
                inr_amount, usd_amount = inr_monthly * 10, usd_monthly * 10
            price_inr = Price(
                plan_id=plan.id, currency="INR", unit_amount_minor=inr_amount
            )
            price_usd = Price(
                plan_id=plan.id, currency="USD", unit_amount_minor=usd_amount
            )
            session.add_all([plan, price_inr, price_usd])
            plans.append((plan, price_inr, price_usd))

    gst = TaxRate(
        name="GST 18% (seed)", basis_points=1800, jurisdiction="IN", is_default=True
    )
    session.add(gst)

    discount = Discount(
        code=f"SEED10{rng.randrange(1000, 9999)}",
        name="Seeded 10% off",
        type=DiscountType.percent,
        value=1000,
        currency=None,
        duration=DiscountDuration.forever,
        max_redemptions=None,
        times_redeemed=0,
        is_active=True,
    )
    session.add(discount)
    session.flush()
    return {"plans": plans, "gst": gst, "discount": discount}


def run_seed(
    session: Session,
    *,
    target_rows: int = 100_000,
    rng_seed: int = 42,
    now: datetime | None = None,
) -> dict[str, int]:
    """Insert a deterministic dataset; the caller owns the transaction.

    Returns the exact row counts inserted per table (the printed truth).
    """
    now = now or datetime.now(UTC)
    rng = random.Random(rng_seed)
    started = time.perf_counter()

    # -- users ---------------------------------------------------------------
    customers = max(50, target_rows // 50)
    password_hash = hash_password(SEED_PASSWORD)
    user_rows: list[dict[str, Any]] = [
        {
            "id": uuid.uuid4(),
            "email": "seed-admin@example.com",
            "password_hash": password_hash,
            "full_name": "Seed Admin",
            "role": UserRole.admin.value,
            "is_active": True,
        },
        {
            "id": uuid.uuid4(),
            "email": "seed-staff@example.com",
            "password_hash": password_hash,
            "full_name": "Seed Staff",
            "role": UserRole.staff.value,
            "is_active": True,
        },
    ]
    for i in range(customers):
        user_rows.append(
            {
                "id": uuid.uuid4(),
                "email": f"seed-cust-{i:06d}@example.com",
                "password_hash": password_hash,
                "full_name": f"Seed Customer {i:06d}",
                "role": UserRole.customer.value,
                "is_active": True,
            }
        )
    _bulk_insert(session, User, user_rows)
    customer_ids = [row["id"] for row in user_rows[2:]]

    # -- catalog -------------------------------------------------------------
    catalog = _seed_catalog(session, rng)
    plans = catalog["plans"]
    plan_by_id = {plan.id: (plan, price_inr, price_usd) for plan, price_inr, price_usd in plans}
    gst: TaxRate = catalog["gst"]
    discount: Discount = catalog["discount"]

    # -- subscriptions -------------------------------------------------------
    sub_rows: list[dict[str, Any]] = []
    for customer_id in customer_ids:
        plan, price_inr, price_usd = plans[rng.randrange(len(plans))]
        currency, price = (
            ("INR", price_inr) if rng.random() < 0.7 else ("USD", price_usd)
        )
        created_at = now - timedelta(days=rng.uniform(1, 360))
        sub_rows.append(
            {
                "id": uuid.uuid4(),
                "customer_id": customer_id,
                "plan_id": plan.id,
                "price_id": price.id,
                "tax_rate_id": gst.id if currency == "INR" else None,
                "discount_id": discount.id if rng.random() < 0.2 else None,
                "quote_id": None,
                "quantity": rng.choice([1, 1, 1, 2, 3, 5]),
                "currency": currency,
                "unit_amount_minor": price.unit_amount_minor,
                "status": "active",  # finalized after invoices exist
                "created_at": created_at,
                "updated_at": created_at,
            }
        )
    _bulk_insert(session, Subscription, sub_rows)

    # -- quotes --------------------------------------------------------------
    quote_rows: list[dict[str, Any]] = []
    for _ in range(len(customer_ids) * 4):
        plan, price_inr, price_usd = plans[rng.randrange(len(plans))]
        currency, price = (
            ("INR", price_inr) if rng.random() < 0.7 else ("USD", price_usd)
        )
        quantity = rng.choice([1, 2, 3])
        subtotal = price.unit_amount_minor * quantity
        has_discount = rng.random() < 0.2
        discount_minor = round_half_up(subtotal, 1000) if has_discount else 0
        net = subtotal - discount_minor
        tax_minor = round_half_up(net, gst.basis_points) if currency == "INR" else 0
        created_at = now - timedelta(days=rng.uniform(1, 180))
        quote_rows.append(
            {
                "id": uuid.uuid4(),
                "customer_id": rng.choice(customer_ids),
                "created_by_id": user_rows[1]["id"],
                "plan_id": plan.id,
                "price_id": price.id,
                "discount_id": discount.id if has_discount else None,
                "tax_rate_id": gst.id if currency == "INR" else None,
                "quantity": quantity,
                "status": _pick(
                    rng,
                    [
                        ("sent", 0.3),
                        ("accepted", 0.25),
                        ("declined", 0.15),
                        ("draft", 0.3),
                    ],
                ),
                "currency": currency,
                "unit_amount_minor": price.unit_amount_minor,
                "subtotal_minor": subtotal,
                "discount_minor": discount_minor,
                "tax_minor": tax_minor,
                "total_minor": net + tax_minor,
                "notes": None,
                "expires_at": created_at + timedelta(days=30),
                "created_at": created_at,
                "updated_at": created_at,
            }
        )
    _bulk_insert(session, Quote, quote_rows)

    # -- invoices + line items + payments ------------------------------------
    # Each invoice costs ~1 (invoice) + 1 (line) + ~0.85 (payments) rows.
    invoice_count = max(100, (target_rows - 2 * len(user_rows) - len(quote_rows)) // 3)
    payment_seq = 0
    invoice_rows: list[dict[str, Any]] = []
    line_rows: list[dict[str, Any]] = []
    payment_rows: list[dict[str, Any]] = []
    # Latest non-void invoice per subscription decides past_due (the billing
    # engine marks past_due from the *current* unpaid invoice, not history).
    latest_invoice: dict[uuid.UUID, tuple[datetime, str, datetime]] = {}
    for n in range(invoice_count):
        sub = sub_rows[rng.randrange(len(sub_rows))]
        plan = plan_by_id[sub["plan_id"]][0]
        days = _UNIT_DAYS[plan.interval_unit]
        subtotal = sub["unit_amount_minor"] * sub["quantity"]
        discount_minor = round_half_up(subtotal, 1000) if sub["discount_id"] else 0
        net = subtotal - discount_minor
        tax_minor = round_half_up(net, gst.basis_points) if sub["tax_rate_id"] else 0
        total = net + tax_minor
        issued_at = now - timedelta(days=rng.uniform(0, 350))
        due_date = issued_at + timedelta(days=7)
        invoice_status = _pick(rng, _INVOICE_MIX)

        amount_paid = 0
        paid_at: datetime | None = None
        voided_at: datetime | None = None
        payment: dict[str, Any] | None = None
        if invoice_status == "paid":
            amount_paid = total
            paid_at = issued_at + timedelta(days=rng.uniform(0.5, 5))
            gateway = "mock" if rng.random() < 0.7 else "manual"
            payment_seq += 1
            payment = {
                "id": uuid.uuid4(),
                "invoice_id": None,
                "customer_id": sub["customer_id"],
                "gateway": gateway,
                "gateway_payment_id": (
                    f"mockpay_seed_{payment_seq:09d}" if gateway == "mock" else None
                ),
                "amount_minor": total,
                "currency": sub["currency"],
                "status": "succeeded",
                "note": "Seed payment",
                "created_by_id": None,
                "created_at": paid_at,
                "succeeded_at": paid_at,
            }
        elif invoice_status == "open":
            roll = rng.random()
            if roll < 0.25:  # pending full attempt
                payment_seq += 1
                payment = {
                    "id": uuid.uuid4(),
                    "invoice_id": None,
                    "customer_id": sub["customer_id"],
                    "gateway": "mock",
                    "gateway_payment_id": f"mockpay_seed_{payment_seq:09d}",
                    "amount_minor": total,
                    "currency": sub["currency"],
                    "status": "pending",
                    "note": None,
                    "created_by_id": None,
                    "created_at": issued_at,
                    "succeeded_at": None,
                }
            elif roll < 0.35:  # failed attempt
                payment_seq += 1
                payment = {
                    "id": uuid.uuid4(),
                    "invoice_id": None,
                    "customer_id": sub["customer_id"],
                    "gateway": "mock",
                    "gateway_payment_id": f"mockpay_seed_{payment_seq:09d}",
                    "amount_minor": total,
                    "currency": sub["currency"],
                    "status": "failed",
                    "note": None,
                    "created_by_id": None,
                    "created_at": issued_at,
                    "succeeded_at": None,
                }
            # past_due is decided from the latest non-void invoice below.
        else:  # void
            voided_at = issued_at + timedelta(days=1)
        if invoice_status != "void" and (
            sub["id"] not in latest_invoice
            or issued_at > latest_invoice[sub["id"]][0]
        ):
            latest_invoice[sub["id"]] = (issued_at, invoice_status, due_date)

        invoice_id = uuid.uuid4()
        if payment is not None:
            payment["invoice_id"] = invoice_id
            payment_rows.append(payment)
        invoice_rows.append(
            {
                "id": invoice_id,
                "number": f"INV-{n + 1:06d}",
                "subscription_id": sub["id"],
                "customer_id": sub["customer_id"],
                "currency": sub["currency"],
                "period_start": issued_at,
                "period_end": issued_at + timedelta(days=days),
                "subtotal_minor": subtotal,
                "discount_minor": discount_minor,
                "tax_minor": tax_minor,
                "total_minor": total,
                "amount_paid_minor": amount_paid,
                "status": invoice_status,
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
                "description": f"{plan.name} billing period",
                "quantity": sub["quantity"],
                "unit_amount_minor": sub["unit_amount_minor"],
                "amount_minor": subtotal,
            }
        )
    _bulk_insert(session, Invoice, invoice_rows)
    _bulk_insert(session, InvoiceLineItem, line_rows)
    _bulk_insert(session, Payment, payment_rows)
    session.add(DocumentCounter(name="invoice", value=invoice_count))

    # -- finalize subscription statuses --------------------------------------
    # A subscription whose LATEST invoice is open and overdue is past_due
    # (mirrors the billing engine); everything else draws from the status
    # mix. Active/trialing period ends sit in the future so the dev billing
    # worker does not stampede on startup.
    status_updates: list[dict[str, Any]] = []
    for row in sub_rows:
        fields: dict[str, Any] = {"id": row["id"]}
        latest = latest_invoice.get(row["id"])
        if latest is not None and latest[1] == "open" and latest[2] < now:
            fields["status"] = "past_due"
            fields["current_period_end"] = now - timedelta(days=1)
        else:
            status = _pick(rng, _STATUS_MIX)
            fields["status"] = status
            if status == "active":
                fields["current_period_start"] = row["created_at"]
                fields["current_period_end"] = now + timedelta(
                    days=rng.uniform(1, 30)
                )
            elif status == "trialing":
                fields["trial_ends_at"] = now + timedelta(days=5)
            elif status == "canceled":
                # Phase 56 invariant: a canceled subscription must record when
                # it was canceled. Keep it in the past so the seeded ledger is
                # consistent with what the cancel path writes.
                fields["canceled_at"] = now - timedelta(days=rng.uniform(0, 30))
        row["status"] = fields["status"]
        status_updates.append(fields)
    for chunk in _batches(status_updates):
        session.execute(update(Subscription), chunk)

    elapsed = time.perf_counter() - started
    counts = {
        "users": len(user_rows),
        "plans": len(plans),
        "subscriptions": len(sub_rows),
        "quotes": len(quote_rows),
        "invoices": len(invoice_rows),
        "invoice_line_items": len(line_rows),
        "payments": len(payment_rows),
    }
    counts["total_rows"] = sum(counts.values())
    print(f"Seed complete in {elapsed:.1f}s: {counts}")
    return counts


_WIPE_ORDER = [
    Payment,
    InvoiceLineItem,
    Invoice,
    Quote,
    Subscription,
    Price,
    Plan,
    Product,
    TaxRate,
    Discount,
    PasswordResetToken,
    User,
    DocumentCounter,
]


def _wipe(session: Session) -> None:
    """Delete every row in FK-safe order (development helper)."""
    for model in _WIPE_ORDER:
        session.query(model).delete(synchronize_session=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed a development database.")
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--db-url", default=None, help="Override DATABASE_URL")
    parser.add_argument(
        "--yes", action="store_true", help="Skip confirmations (e.g. test DB)"
    )
    parser.add_argument(
        "--wipe",
        action="store_true",
        help="Delete existing rows first (required when the DB is not empty)",
    )
    parser.add_argument(
        "--if-empty",
        action="store_true",
        help="Exit 0 without seeding when the database already has data "
        "(used by the container startup so restarts stay fast)",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    if settings.app_env == "production":
        print("Refusing to seed a production environment.")
        return 2
    url = args.db_url or str(settings.database_url)
    if "_test" in url and not args.yes:
        print("That looks like the test database; pass --yes to confirm.")
        return 2

    engine = create_engine(url, future=True)
    with Session(engine) as session:
        has_data = bool(session.scalar(select(func.count()).select_from(Invoice)))
        if has_data and args.if_empty:
            print("Database already seeded; skipping (--if-empty).")
            return 0
        if args.wipe:
            _wipe(session)
        elif has_data:
            print(
                "The database already contains invoices; refusing to seed on "
                "top of existing data. Re-run with --wipe to replace it."
            )
            return 2
        run_seed(session, target_rows=args.rows, rng_seed=args.seed)
        session.commit()
    engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
