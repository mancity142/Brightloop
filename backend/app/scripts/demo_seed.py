"""Small, deterministic demo dataset (Phase 56).

Unlike ``app.scripts.seed`` (100k-row performance fixture), this creates a
narratable handful of accounts and states for a demo or manual QA:

- Ada: active subscription, first invoice paid in full;
- Grace: trialing subscription (no invoice yet);
- Linus: past-due subscription whose next period is scheduled to cancel.

Everything is created through the same services as production, so the
ledger invariants must report zero (the script checks and prints them).

Usage (from ``backend/``)::

    uv run python -m app.scripts.demo_seed

It is idempotent by email: if the demo accounts exist it reports that and
exits without touching anything. Refuses to run with ``APP_ENV=production``.
"""

from __future__ import annotations

import json
import sys
from datetime import timedelta

import structlog

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.db import dispose_engine, get_session_factory
from app.core.security import hash_password
from app.models.catalog import (
    IntervalUnit,
    Plan,
    PlanStatus,
    Price,
    Product,
    TaxRate,
)
from app.models.invoices import Invoice
from app.models.user import User, UserRole
from app.services.billing_engine import run_billing_cycle
from app.services.ledger_invariants import check_ledger_invariants
from app.services.payment_service import PaymentService
from app.services.subscription_service import SubscriptionService

logger = structlog.get_logger(__name__)

PASSWORD = "Demo!Pass123"
DEMO_EMAILS = (
    "demo.ada@example.com",
    "demo.grace@example.com",
    "demo.linus@example.com",
)


def _get_or_create_catalog(session) -> tuple[Plan, Price, Plan, Price, TaxRate]:
    product = Product(name="Brightloop Cloud", description="Demo product")
    session.add(product)
    session.flush()
    tax = TaxRate(name="GST", basis_points=1800, jurisdiction="IN")
    startup = Plan(
        product_id=product.id,
        name="Startup",
        status=PlanStatus.active,
        interval_unit=IntervalUnit.month,
        interval_count=1,
        trial_days=0,
    )
    scale = Plan(
        product_id=product.id,
        name="Scale",
        status=PlanStatus.active,
        interval_unit=IntervalUnit.month,
        interval_count=1,
        trial_days=14,
    )
    session.add_all([tax, startup, scale])
    session.flush()
    startup_price = Price(
        plan_id=startup.id, currency="INR", unit_amount_minor=999_00
    )
    scale_price = Price(plan_id=scale.id, currency="INR", unit_amount_minor=4_999_00)
    session.add_all([startup_price, scale_price])
    session.flush()
    return startup, startup_price, scale, scale_price, tax


def main() -> int:
    if get_settings().app_env == "production":
        print("Refusing to seed demo data in production.", file=sys.stderr)
        return 2

    session = get_session_factory()()
    created: dict[str, object] = {}
    try:
        existing = (
            session.query(User).filter(User.email.in_(DEMO_EMAILS)).count()
        )
        if existing:
            print(
                json.dumps(
                    {"status": "already_seeded", "accounts": list(DEMO_EMAILS)},
                    indent=2,
                )
            )
            return 0

        customers = [
            User(
                email=email,
                password_hash=hash_password(PASSWORD),
                full_name=name,
                role=UserRole.customer,
            )
            for email, name in zip(
                DEMO_EMAILS, ("Ada Lovelace", "Grace Hopper", "Linus Torvalds"),
                strict=True,
            )
        ]
        admin = User(
            email="demo.admin@example.com",
            password_hash=hash_password(PASSWORD),
            full_name="Demo Admin",
            role=UserRole.admin,
        )
        session.add_all([*customers, admin])
        session.flush()

        startup, startup_price, scale, scale_price, tax = _get_or_create_catalog(
            session
        )
        service = SubscriptionService(session)

        ada, grace, linus = customers
        ada_sub = service.create_direct(
            actor=admin,
            customer_id=ada.id,
            plan_id=startup.id,
            price_id=startup_price.id,
            quantity=1,
            tax_rate_id=tax.id,
        )
        ada_invoice = session.query(Invoice).filter(
            Invoice.subscription_id == ada_sub.id
        ).one()
        PaymentService(session).record_manual(
            ada_invoice.id,
            actor=admin,
            amount_minor=ada_invoice.total_minor,
            note="Demo payment (bank transfer)",
        )

        grace_sub = service.create_direct(
            actor=admin,
            customer_id=grace.id,
            plan_id=scale.id,
            price_id=scale_price.id,
            quantity=2,
            tax_rate_id=tax.id,
        )

        linus_sub = service.create_direct(
            actor=admin,
            customer_id=linus.id,
            plan_id=startup.id,
            price_id=startup_price.id,
            quantity=1,
            tax_rate_id=tax.id,
        )
        linus_invoice = session.query(Invoice).filter(
            Invoice.subscription_id == linus_sub.id
        ).one()
        linus_invoice.due_date = utcnow() - timedelta(days=2)
        session.flush()
        run_billing_cycle(session, now=utcnow())
        service.cancel(
            linus_sub.id,
            actor=admin,
            reason="Demo: cancelling at period end",
            at_period_end=True,
        )

        created = {
            "password": PASSWORD,
            "customers": [u.email for u in customers],
            "admin": admin.email,
            "subscriptions": {
                "ada": {
                    "id": str(ada_sub.id),
                    "status": ada_sub.status.value,
                    "invoice": ada_invoice.number,
                    "invoice_status": ada_invoice.status.value,
                },
                "grace": {
                    "id": str(grace_sub.id),
                    "status": grace_sub.status.value,
                    "trial_ends_at": (
                        grace_sub.trial_ends_at.isoformat()
                        if grace_sub.trial_ends_at
                        else None
                    ),
                },
                "linus": {
                    "id": str(linus_sub.id),
                    "status": linus_sub.status.value,
                    "invoice": linus_invoice.number,
                    "cancel_at_period_end": linus_sub.cancel_at_period_end,
                },
            },
        }
        session.commit()
    except Exception:
        session.rollback()
        logger.exception("demo_seed_failed")
        raise
    finally:
        session.close()

    verify = get_session_factory()()
    try:
        invariants = check_ledger_invariants(verify)
    finally:
        verify.close()
        dispose_engine()

    created["ledger_invariants"] = invariants
    print(json.dumps(created, indent=2, sort_keys=True))
    if invariants["total"] != 0:
        print("Ledger invariants failed after seeding.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
