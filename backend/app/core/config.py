"""Application configuration, loaded exclusively from environment variables.

All runtime configuration flows through pydantic-settings with an ``APP_ENV``
split (development | test | production). Never commit secrets; see
``.env.example`` at the repo root for the full variable list.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, PostgresDsn, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "test", "production"] = "development"
    app_name: str = "Brightloop Billing"
    debug: bool = False

    # -- Database -----------------------------------------------------------
    database_url: PostgresDsn = PostgresDsn(
        "postgresql+psycopg://brightloop:brightloop@localhost:5432/brightloop"
    )
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_pre_ping: bool = True
    sql_echo: bool = False

    # -- Security / auth ----------------------------------------------------
    jwt_secret: str = "dev-only-secret-not-for-production-0123456789abcdef"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60 * 24  # 24h for demo ergonomics
    reset_token_minutes: int = 30
    cookie_name: str = "bl_session"
    cookie_secure: bool = False  # forced True in production on startup
    metrics_scrape_token: str = ""  # static bearer token for /metrics scraping

    # -- Rate limiting (per-process unless REDIS_URL is set; DECISIONS-023) ---
    redis_url: str = ""  # e.g. redis://redis:6379/0 -> shared sliding window
    login_rate_limit: int = 5
    login_rate_window_seconds: int = 300
    register_rate_limit: int = 5
    register_rate_window_seconds: int = 3600
    forgot_rate_limit: int = 3
    forgot_rate_window_seconds: int = 3600
    reset_rate_limit: int = 10
    reset_rate_window_seconds: int = 3600
    # Account lockout (Sprint 3, database-backed in Sprint 4): five wrong
    # passwords within 15 minutes lock the email for 15 minutes regardless of
    # source IP, so rotating IPs does not bypass the per-IP rate limit. The
    # state lives in ``login_lockouts`` (shared across workers, survives a
    # restart); a successful login clears the counter.
    login_lockout_attempts: int = 5
    login_lockout_seconds: int = 900

    # -- Billing -------------------------------------------------------------
    invoice_due_days: int = 7
    # Seller identity printed on invoice PDFs. Keep the address empty until a
    # real legal address is configured; the renderer omits blank lines.
    invoice_seller_name: str = "Brightloop Billing"
    invoice_seller_address: str = ""
    invoice_seller_tax_id: str = ""
    # Dunning ladder (Stage D Phase 27): day offsets past the due date.
    # Position kinds: last-1 = final notice, last = suspend; rest reminders.
    dunning_schedule_days: str = "0,3,7,10"
    # Dunning holdout (Sprint 4): deterministic share (by invoice id hash) of
    # invoices that receive NO reminder, retry or suspension so the recovery
    # report can compare a randomized control arm against the treated arm.
    # 0 disables the holdout; tests run with 0 so ladder assertions stay exact.
    dunning_holdout_percent: int = Field(default=10, ge=0, le=50)
    # Self-serve cancellation save offer (Sprint 3). The action is configurable
    # per deployment; the discount percent is in whole percent (20 = 20%).
    retention_save_action: Literal["pause_one_month", "retention_discount"] = (
        "pause_one_month"
    )
    retention_discount_percent: int = 20
    # Retention (Stage D Phase 28): password-reset tokens are purged once
    # used, or expired by this many days. Financial tables are never touched.
    retention_reset_token_days: int = 30
    # Outbox history (Phase 47): terminal email rows are purged after this
    # many days; bodies are blanked as soon as a row is terminal.
    retention_outbox_days: int = 30
    # Operational telemetry (Sprint 4.1): Alertmanager notifications and
    # login-lockout rows are high-volume, non-financial and are pruned once
    # older than these windows. Active lockouts are never pruned early.
    retention_alert_events_days: int = 30
    retention_login_lockouts_days: int = 30
    # Churn evaluation (Phase 71): the worker persists at most one evaluation
    # run per UTC day so the gate has a history without a manual button. It
    # never changes the live score; disable to stop scheduled runs.
    churn_evaluation_daily_enabled: bool = True

    # -- Outbound webhooks (Phase 52) ----------------------------------------
    # Encrypts endpoint signing secrets at rest. Empty falls back to
    # JWT_SECRET (development only): set an independent key in production.
    webhook_secret_encryption_key: str = ""
    # SSRF guard: deliveries must not reach loopback/private/link-local
    # addresses. Enabled only for the test suite, which uses a local sink.
    webhook_allow_private_hosts: bool = False
    # Terminal (succeeded/dead) deliveries are pruned after this window.
    retention_webhook_days: int = 30

    # -- Payments ------------------------------------------------------------
    payment_webhook_secret: str = "dev-only-webhook-secret-0123456789abcdef"
    # Checkout gateway used when the API caller does not name one. ``mock`` and
    # ``chaos`` are dev/test-only; production refuses to boot with them so a
    # fake capture can never be mistaken for a real payment (Phase 76).
    gateway_default: str = "mock"
    # Webhook replay window: a delivery whose timestamp is older (or further
    # in the future) than this is rejected (Phase 76).
    webhook_timestamp_tolerance_seconds: int = 300
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    # Stripe publishable key (pk_test_... / pk_live_...), non-secret by design.
    # Only the browser sees it: GET /api/v1/payment-methods/config exposes it
    # to a signed-in user when both it and STRIPE_SECRET_KEY are configured,
    # which switches the customer portal to the Stripe Elements card form.
    # Empty keeps the token-paste attach form (Sprint 4).
    stripe_publishable_key: str = ""
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""

    # -- Email ---------------------------------------------------------------
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_tls: Literal["none", "starttls", "ssl"] = "none"
    email_from: str = "billing@brightloop.test"
    reset_base_url: str = "http://localhost:5173/reset-password"

    # -- CORS ---------------------------------------------------------------
    # NoDecode: CORS_ORIGINS arrives as a comma-separated string, not JSON;
    # the `_split_origins` validator below parses it (DECISIONS-024 note).
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173"]
    )

    # -- Misc ---------------------------------------------------------------
    default_currency: str = "INR"
    log_level: str = "INFO"

    # -- Billing Copilot (Phase 62) ------------------------------------------
    # Empty base URL or key selects the deterministic provider: no network,
    # no API key, identical answers. Both set -> OpenAI-compatible tool
    # calling with a hard fallback on any failure.
    copilot_base_url: str = ""
    copilot_api_key: str = ""
    copilot_model: str = "gpt-4o-mini"
    copilot_timeout_seconds: float = 10.0
    # Directory mounted read-only from the backup container's status volume
    # (Phase 60). The backup scripts write verified-timestamp *.prom files
    # here; /metrics republishes them. Missing directory/file = no series.
    backup_status_dir: str = "/var/lib/brightloop/backup-status"

    # -- Alerting (Sprint 4) -------------------------------------------------
    # Shared secret Alertmanager presents as ``Authorization: Bearer <token>``
    # to POST /api/v1/alerts/webhook. Empty disables the receiver (503) so an
    # unconfigured deployment cannot ingest unauthenticated alert rows. The
    # receiver only records Alertmanager notifications for the admin alert
    # log; it never pages anyone itself.
    alert_webhook_token: str = ""
    # Optional outbound paging webhook (Sprint 4.1). Empty URL keeps the
    # receiver log-only. When set, each newly ingested notification is queued
    # durably and delivered by the worker with retries/backoff; ingest commits
    # first, so a paging failure can never reject or roll back an alert row.
    alert_paging_webhook_url: str = ""
    # Optional HMAC-SHA256 signing secret for paging deliveries. When set,
    # requests carry X-Brightloop-Signature: t=<unix>,v1=<hex>, matching the
    # customer webhook signature format.
    alert_paging_webhook_secret: str = ""

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, v: object) -> object:
        if isinstance(v, str):
            return [origin.strip() for origin in v.split(",") if origin.strip()]
        return v


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if settings.stripe_publishable_key and not settings.stripe_publishable_key.startswith(
        "pk_"
    ):
        # Publishable keys are deliberately client-visible; a secret key or
        # placeholder pasted here must fail at startup rather than ship to
        # browsers.
        raise RuntimeError(
            "STRIPE_PUBLISHABLE_KEY must be a Stripe publishable key (pk_...)."
        )
    if settings.app_env == "production":
        if settings.jwt_secret in (
            "",
            "dev-only-secret-not-for-production-0123456789abcdef",
        ) or settings.payment_webhook_secret in (
            "",
            "dev-only-webhook-secret-0123456789abcdef",
        ):
            raise RuntimeError(
                "APP_ENV=production requires a real JWT_SECRET and PAYMENT_WEBHOOK_SECRET"
            )
        settings.cookie_secure = True
        settings.debug = False
        if settings.gateway_default not in ("razorpay", "stripe"):
            raise RuntimeError(
                "APP_ENV=production requires GATEWAY_DEFAULT to be a real "
                "gateway (razorpay or stripe); mock/chaos are dev/test only."
            )
        if settings.gateway_default == "razorpay" and not (
            settings.razorpay_key_id
            and settings.razorpay_key_secret
            and settings.razorpay_webhook_secret
        ):
            raise RuntimeError(
                "GATEWAY_DEFAULT=razorpay requires RAZORPAY_KEY_ID, "
                "RAZORPAY_KEY_SECRET and RAZORPAY_WEBHOOK_SECRET."
            )
        if settings.gateway_default == "stripe" and not (
            settings.stripe_secret_key and settings.stripe_webhook_secret
        ):
            raise RuntimeError(
                "GATEWAY_DEFAULT=stripe requires STRIPE_SECRET_KEY and "
                "STRIPE_WEBHOOK_SECRET."
            )
    return settings
