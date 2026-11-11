"""Structured JSON logging via structlog.

Every log line is a single JSON object with a timestamp, level, event and any
structured context. The ASGI middleware in ``app.api.middleware`` injects a
per-request ``request_id`` into the contextvars so log lines can be correlated
with responses (the ``X-Request-ID`` response header).
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

from app.core.config import get_settings


def configure_logging() -> None:
    settings = get_settings()
    level = getattr(logging, settings.log_level.upper(), logging.INFO)

    timestamper = structlog.processors.TimeStamper(fmt="iso", utc=True)
    shared: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        timestamper,
    ]

    if settings.app_env == "development" and not settings.debug:
        renderer: Any = structlog.dev.ConsoleRenderer()
    elif settings.app_env == "development":
        renderer = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.processors.JSONRenderer()

    structlog.configure(
        processors=[*shared, structlog.processors.StackInfoRenderer(), renderer],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=True,
    )

    # Quiet the noisier stdlib loggers but keep their output JSON-ish minimal.
    logging.basicConfig(level=level, stream=sys.stdout, format="%(message)s")
    for noisy in ("uvicorn.access", "uvicorn.error", "sqlalchemy.engine"):
        logging.getLogger(noisy).handlers.clear()
        logging.getLogger(noisy).propagate = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
