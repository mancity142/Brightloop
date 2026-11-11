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
