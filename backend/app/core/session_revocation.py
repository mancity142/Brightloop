"""Session revocation: server-side invalidation of issued access tokens.

Access tokens carry a ``jti`` claim (Phase 20). Logout records the token's
``jti`` in a denylist whose TTL equals the token's remaining life, and
``app.api.deps.get_current_user`` rejects listed tokens. A password reset
additionally moves a per-user cutoff timestamp: every token issued before it
(by ``iat``) is rejected, so existing sessions cannot outlive a credential
change. See DECISIONS-032 for the full trade-off discussion.

Stores, in order of preference:

- ``RedisRevocationStore`` when ``REDIS_URL`` is set - the denylist survives
  restarts and is shared across processes/replicas.
- ``InProcessRevocationStore`` otherwise - per process, best effort, and it
  resets on restart (a documented limitation, not a security property).

Like the rate limiter (DECISIONS-023), checks *fail open* when the store is
unreachable: a revocation-store outage must not lock every user out of a
working system. Failures are logged loudly so operators can see them.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

_JTI_PREFIX = "bl:rev:jti:"
_USER_PREFIX = "bl:rev:user:"


class InProcessRevocationStore:
    """Per-process denylist (single process only, resets on restart)."""

    def __init__(self) -> None:
        self._revoked_jtis: dict[str, float] = {}  # jti -> expiry epoch
        self._user_cutoffs: dict[str, float] = {}  # user id -> cutoff epoch
        self._lock = threading.Lock()

    def revoke(self, *, jti: str, expires_at: float) -> None:
        now = time.time()
        with self._lock:
            if expires_at > now:
                self._revoked_jtis[jti] = expires_at

    def revoke_all_for_user(
        self, *, user_id: str, before_epoch: float, ttl_seconds: float
    ) -> None:
        with self._lock:
            self._user_cutoffs[user_id] = before_epoch

    def is_revoked(
        self, *, jti: str | None, user_id: str, issued_at: float
    ) -> bool:
        now = time.time()
        with self._lock:
            cutoff = self._user_cutoffs.get(user_id)
            if cutoff is not None and issued_at < cutoff:
                return True
            if jti is not None:
                expires_at = self._revoked_jtis.get(jti)
                if expires_at is not None:
                    if expires_at > now:
                        return True
                    # Opportunistic cleanup of expired entries.
                    self._revoked_jtis = {
                        k: v for k, v in self._revoked_jtis.items() if v > now
                    }
            return False

    def reset(self) -> None:
        with self._lock:
            self._revoked_jtis.clear()
            self._user_cutoffs.clear()


class RedisRevocationStore:
    """Shared revocation store backed by Redis keys with bounded TTLs.

    ``clock`` is injectable for tests.
    """

    def __init__(self, client: Any, clock: Callable[[], float] = time.time) -> None:
        self._client = client
        self._clock = clock

    def revoke(self, *, jti: str, expires_at: float) -> None:
        ttl_seconds = int(expires_at - self._clock())
        if ttl_seconds <= 0:
            return  # Token already expired; nothing to remember.
        try:
            self._client.set(f"{_JTI_PREFIX}{jti}", "1", ex=ttl_seconds)
        except Exception:
            logger.exception("revocation_store_unavailable", backend="redis")

    def revoke_all_for_user(
        self, *, user_id: str, before_epoch: float, ttl_seconds: float
    ) -> None:
        try:
            self._client.set(
                f"{_USER_PREFIX}{user_id}", repr(before_epoch), ex=max(1, int(ttl_seconds))
            )
        except Exception:
            logger.exception("revocation_store_unavailable", backend="redis")

    def is_revoked(
        self, *, jti: str | None, user_id: str, issued_at: float
    ) -> bool:
        try:
            if jti is not None and self._client.exists(f"{_JTI_PREFIX}{jti}"):
                return True
            raw = self._client.get(f"{_USER_PREFIX}{user_id}")
            if raw is not None and issued_at < float(raw):
                return True
        except Exception:
            # Fail open: availability over strictness (DECISIONS-032).
            logger.exception("revocation_store_unavailable", backend="redis")
        return False

    def reset(self) -> None:
        try:
            keys = list(self._client.scan_iter(f"{_JTI_PREFIX}*"))
            keys += list(self._client.scan_iter(f"{_USER_PREFIX}*"))
            if keys:
                self._client.delete(*keys)
        except Exception:
            logger.exception("revocation_store_reset_failed", backend="redis")


# Store type union (mirrors the rate-limiter union style).
RevocationStore = InProcessRevocationStore | RedisRevocationStore

_store: RevocationStore | None = None


def get_revocation_store() -> RevocationStore:
    global _store
    if _store is None:
        from app.core.config import get_settings

        redis_url = get_settings().redis_url
        if redis_url:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(redis_url, decode_responses=True)
            _store = RedisRevocationStore(client)
        else:
            _store = InProcessRevocationStore()
    return _store


def set_revocation_store(store: RevocationStore | None) -> None:
    """Override the global store (tests); ``None`` restores lazy creation."""
    global _store
    _store = store
