"""Create the first admin account for a production deployment.

The demo stack seeds accounts (`app.scripts.seed`); a production deployment
must never run synthetic seed data. This script creates exactly one admin:

    python -m app.scripts.create_admin

Reads ``ADMIN_EMAIL`` and ``ADMIN_PASSWORD`` from the environment (no
interactive prompts, no argv secrets). Idempotent: an existing account with
the same email is reported and left untouched; the script never reveals
whether an email exists beyond the admin running it.
"""

from __future__ import annotations

import os
import sys

import structlog
from pydantic import EmailStr, TypeAdapter

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.errors import ValidationError
from app.core.security import hash_password, validate_password_policy
from app.models.user import UserRole
from app.repositories.user_repository import UserRepository

logger = structlog.get_logger(__name__)

_email_adapter: TypeAdapter[EmailStr] = TypeAdapter(EmailStr)


def main() -> int:
    raw_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not raw_email or not password:
        print(
            "Set ADMIN_EMAIL and ADMIN_PASSWORD in the environment; "
            "refusing to create an admin without credentials.",
            file=sys.stderr,
        )
        return 2
    try:
        # Same validation the register endpoint applies, so the bootstrap
        # account can actually log in (a reserved TLD like .test would be
        # rejected by the API and the account would be unusable).
        email = _email_adapter.validate_python(raw_email)
    except ValueError as exc:
        print(f"ADMIN_EMAIL is not a valid email address: {exc}", file=sys.stderr)
        return 2
    try:
        validate_password_policy(password)
    except ValidationError as exc:
        print(str(exc.message), file=sys.stderr)
        return 2

    factory = get_session_factory()
    session = factory()
    try:
        repo = UserRepository(session)
        existing = repo.get_by_email(email)
        if existing is not None:
            print(
                f"An account for {email} already exists (role: "
                f"{existing.role.value}); nothing was changed."
            )
            return 0
        repo.create(
            email=email,
            password_hash=hash_password(password),
            full_name=os.environ.get("ADMIN_FULL_NAME", "Admin"),
            role=UserRole.admin,
        )
        session.commit()
    finally:
        session.close()

    settings = get_settings()
    print(
        f"Admin {email} created. The first login is via "
        f"{'HTTPS' if settings.cookie_secure else 'HTTP'}; the password was "
        "validated against the app policy and hashed with Argon2id."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
