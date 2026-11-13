"""SQLAlchemy 2.x engine/session setup (sync engine, psycopg3 driver).

Repositories use ``Session`` from this module; the app exposes a scoped
request session via FastAPI dependency ``get_db`` in ``app.api.deps``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, ClassVar

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""

    type_annotation_map: ClassVar[dict[type[Any], Any]] = {}


def make_engine() -> Any:
    settings = get_settings()
    return create_engine(
        str(settings.database_url),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=settings.db_pool_pre_ping,
        echo=settings.sql_echo,
        future=True,
    )


_engine: Any = None
_session_factory: sessionmaker[Session] | None = None


def get_engine() -> Any:
    global _engine
    if _engine is None:
        _engine = make_engine()
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(
            bind=get_engine(), autoflush=False, expire_on_commit=False, future=True
        )
    return _session_factory


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding the request-scoped session.

    The transaction is owned by ``DbTransactionMiddleware`` (commit before
    the response is delivered); this dependency only supplies the session.
    If no middleware-owned session exists (non-HTTP usage), it falls back to
    owning one itself.
    """
    from app.api.middleware import get_request_session

    session = get_request_session()
    if session is not None:
        yield session
        return
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
        _engine = None
        _session_factory = None
