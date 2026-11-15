"""Password hashing/policy and JWT helpers.

Passwords are hashed with Argon2id. Access tokens are signed JWTs delivered in
an httpOnly cookie (see ``app.api.auth``). Each token carries a ``jti`` claim;
logout records it in the revocation store (``app.core.session_revocation``) so
a token can be invalidated server-side before its ``exp`` (Phase 20,
DECISIONS-032).
"""

from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import get_settings
from app.core.errors import ValidationError

_hasher = PasswordHasher()

# Burned when the email is unknown so login timing does not leak existence.
_DUMMY_HASH = _hasher.hash("dummy-password-not-real")

PASSWORD_POLICY_MESSAGE = (
    "Password must be at least 8 characters long and contain an uppercase "
    "letter, a lowercase letter, and a special character."
)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    return True


def verify_dummy_password(password: str) -> None:
    """Verify a throwaway hash to keep timing consistent for unknown emails."""
    with contextlib.suppress(VerifyMismatchError, VerificationError, InvalidHashError):
        _hasher.verify(_DUMMY_HASH, password)


def validate_password_policy(password: str) -> None:
    if (
        len(password) < 8
        or not any(c.isupper() for c in password)
        or not any(c.islower() for c in password)
        or not any(not c.isalnum() for c in password)
    ):
        raise ValidationError(PASSWORD_POLICY_MESSAGE, details={"field": "password"})


def create_access_token(user_id: uuid.UUID, role: str) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "role": role,
        "type": "access",
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": now + timedelta(minutes=settings.access_token_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, object]:
    """Decode and validate a JWT; raises jwt.PyJWTError on any problem."""
    settings = get_settings()
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        options={"require": ["exp", "sub", "type"]},
    )
