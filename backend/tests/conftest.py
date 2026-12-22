"""Pytest fixtures. A disposable Postgres database is created per test session."""

from __future__ import annotations

import os

import pytest

# Test config must be set before app import (settings read env at import time).
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://brightloop:brightloop@localhost:5432/brightloop_test",
)
# Razorpay/Stripe webhook secrets for the webhook integration tests (DECISIONS-027).
os.environ.setdefault("RAZORPAY_WEBHOOK_SECRET", "test-rzp-wh-secret")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "test-stripe-wh-secret")
# Outbound webhook tests deliver to a local HTTP sink; the SSRF guard is
# enabled in every real environment (Phase 52).
os.environ.setdefault("WEBHOOK_ALLOW_PRIVATE_HOSTS", "true")
os.environ.setdefault("WEBHOOK_SECRET_ENCRYPTION_KEY", "test-webhook-encryption-key")
# Dunning holdout defaults to 0 in tests so ladder assertions stay exact;
# holdout-specific tests override the setting explicitly.
os.environ.setdefault("DUNNING_HOLDOUT_PERCENT", "0")

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.db import get_engine, get_session_factory
from app.main import create_app


def _database_available() -> bool:
    try:
        engine = get_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


DB_AVAILABLE = _database_available()


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    """Process-global state must not leak across tests.

    Rate-limiter windows, revoked tokens and the cached DB metrics
    exposition (Phase 60) are all module-level; the test schema is dropped
    between tests, so a cached gauge body would otherwise describe the
    previous test's database.
    """
    from app.api.health import reset_db_gauge_cache
    from app.core.rate_limit import get_rate_limiter
    from app.core.session_revocation import set_revocation_store

    get_rate_limiter().reset()
    set_revocation_store(None)
    reset_db_gauge_cache()
    yield
    get_rate_limiter().reset()
    set_revocation_store(None)
    reset_db_gauge_cache()


@pytest.fixture()
def email_sender(app: FastAPI):
    """The app's test-mode email sender, cleared before each test."""
    from app.services.email import InMemoryEmailSender

    sender = app.state.email_sender
    if isinstance(sender, InMemoryEmailSender):
        sender.sent.clear()
    return sender


@pytest.fixture(scope="session")
def app() -> FastAPI:
    if not DB_AVAILABLE:
        pytest.skip("Postgres test database not available; start docker compose")
    return create_app()


@pytest.fixture()
def client(app: FastAPI) -> TestClient:
    """Test client with schema reset per test for isolation."""
    engine = get_engine()
    from app.core.db import Base

    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    Base.metadata.create_all(engine)
    with TestClient(app) as test_client:
        # Strict CSRF (Sprint 4): cookie-authenticated unsafe requests need an
        # Origin/Referer. Tests act like a same-origin browser on the test host.
        test_client.headers["Origin"] = "http://testserver"
        yield test_client
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))


@pytest.fixture()
def db_session(app: FastAPI):
    SessionFactory = get_session_factory()
    session = SessionFactory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
