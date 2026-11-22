"""Encryption for per-customer webhook signing secrets (Phase 52).

A webhook endpoint needs its HMAC secret back on every delivery, so the
secret cannot be stored as a one-way hash. It is stored encrypted with a
key derived from configuration:

- ``WEBHOOK_SECRET_ENCRYPTION_KEY`` when set (recommended: independent of
  the JWT secret, so rotating sessions does not break webhooks);
- otherwise ``JWT_SECRET`` (development convenience only).

Rotating either key makes existing endpoint secrets unreadable. The
supported recovery is to rotate each endpoint's secret through the API,
which re-encrypts it under the current key. This is documented rather than
silently handled, because a migration would need the old key anyway.
"""

from __future__ import annotations

import base64

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings
from app.core.errors import AppError

_SALT = b"brightloop.webhook.v1"
_INFO = b"webhook-signing-secret"


def _fernet() -> Fernet:
    settings = get_settings()
    material = settings.webhook_secret_encryption_key or settings.jwt_secret
    derived = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_SALT,
        info=_INFO,
    ).derive(material.encode())
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt_secret(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt_secret(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise AppError(
            "The webhook signing secret cannot be decrypted with the current key. "
            "Rotate the endpoint secret.",
            status_code=500,
        ) from exc
