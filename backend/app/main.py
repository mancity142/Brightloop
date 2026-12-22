"""FastAPI application factory.

Routers parse and respond; business rules live in the service layer; database
access lives in repositories (added in later phases).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    admin,
    alerts,
    analytics,
    audit,
    auth,
    catalog,
    churn,
    consents,
    discounts,
    entitlements,
    gdpr,
    health,
    intelligence,
    invoices,
    payment_methods,
    payments,
    quotes,
    reconciliation,
    recovery,
    subscriptions,
    taxes,
    usage,
    webhook_endpoints,
    webhooks,
)
from app.api.middleware import (
    CsrfMiddleware,
    DbTransactionMiddleware,
    MetricsMiddleware,
    RequestContextMiddleware,
)
from app.core.clock import SystemClock
from app.core.config import get_settings
from app.core.db import dispose_engine, get_engine
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.services.email import build_email_sender


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    get_engine()
    yield
    dispose_engine()


def create_app() -> FastAPI:
    configure_logging()
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Request-ID", "Idempotency-Key"],
        expose_headers=["X-Request-ID"],
    )
    # Transaction commits must happen before responses are delivered
    # (DECISIONS-021); the request-context middleware stays outermost so the
    # access log also covers commit time.
    app.add_middleware(CsrfMiddleware)
    app.add_middleware(DbTransactionMiddleware)
    app.add_middleware(RequestContextMiddleware)
    # Metrics must be outermost (added last) so timings cover everything.
    app.add_middleware(MetricsMiddleware)

    register_error_handlers(app)

    app.state.email_sender = build_email_sender(settings)
    # Business time is injectable (Phase 56). Tests and demo scripts replace
    # this clock; routes/services call ``app.core.clock.utcnow`` so the
    # middleware, handlers and worker all observe one consistent "now".
    app.state.clock = SystemClock()

    app.include_router(health.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(admin.router, prefix="/api/v1")
    app.include_router(audit.router, prefix="/api/v1")
    app.include_router(analytics.router, prefix="/api/v1")
    app.include_router(intelligence.router, prefix="/api/v1")
    app.include_router(churn.router, prefix="/api/v1")
    app.include_router(recovery.router, prefix="/api/v1")
    app.include_router(alerts.admin_router, prefix="/api/v1")
    # Alertmanager webhook receiver: bearer-token auth (ALERT_WEBHOOK_TOKEN),
    # no session cookie. Registered like the gateway webhooks, outside auth.
    app.include_router(alerts.router, prefix="/api/v1")
    app.include_router(catalog.router, prefix="/api/v1")
    app.include_router(entitlements.router, prefix="/api/v1")
    app.include_router(taxes.router, prefix="/api/v1")
    app.include_router(quotes.router, prefix="/api/v1")
    app.include_router(subscriptions.router, prefix="/api/v1")
    app.include_router(usage.router, prefix="/api/v1")
    app.include_router(invoices.router, prefix="/api/v1")
    app.include_router(discounts.router, prefix="/api/v1")
    app.include_router(gdpr.router, prefix="/api/v1")
    app.include_router(consents.router, prefix="/api/v1")
    app.include_router(payments.router, prefix="/api/v1")
    app.include_router(payment_methods.router, prefix="/api/v1")
    app.include_router(reconciliation.router, prefix="/api/v1")
    app.include_router(webhook_endpoints.router, prefix="/api/v1")
    # Inbound gateway webhooks are gateway-facing: no /api/v1 prefix, no
    # session auth (the signature is the authenticator).
    app.include_router(webhooks.router)

    return app


app = create_app()
