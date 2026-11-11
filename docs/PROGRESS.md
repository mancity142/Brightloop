# Progress

Dated log of what was done, what is next, known issues. This file is the
resume protocol: on any session restart, read this, `docs/DECISIONS.md` and the
git log, then continue from the next unfinished phase.

---

## 2026-11-11 - Phase 0: monorepo, tooling, DB, logging, error format

**Done**
- Monorepo created at `B:\projects\brightloop` (`backend/`, `frontend/`, `ml/`,
  `infra/`, `docs/`, `scripts/`), git-initialised.
- Chose to start fresh rather than reuse the attached Flask/MySQL prototype
  (`oddo_subcription_management_system-main.zip`); rationale in DECISIONS-001.
- FastAPI app factory (`backend/app/main.py`) with CORS, request-ID middleware
  (ContextVar-based, concurrency-safe), structured JSON logging (structlog).
- Consistent error format `{error: {code, message, details, request_id}}` with
  `AppError` hierarchy; handlers for validation, HTTP, and unhandled errors.
- Config via pydantic-settings from env only; `.env.example` committed;
  production guard requires a real JWT secret and forces secure cookies.
- SQLAlchemy 2.x sync engine (psycopg3), session-per-request dependency,
  Alembic wired to app settings with autogathered metadata; baseline
  migration `0001_baseline` (no tables yet).
- `infra/docker-compose.yml`: Postgres 16, Mailpit (SMTP), backend service with
  migrate-then-serve command; dev `backend/Dockerfile` (hardened in Phase 11).
- CI skeleton `.github/workflows/ci.yml`: ruff, mypy, pytest against a Postgres
  service container.
- Tests: Phase 0 smoke tests (health, ready, error shape, request-ID echo).

**Next**: Phase 1 - auth (password policy, reset flow), RBAC, staff-only-via-admin
user creation, rate limiting, full auth test suite.

**Known issues / notes**
- Local interpreter is Python 3.14; the project pins 3.12 and uv provides it
  (see DECISIONS-002).
- Frontend scaffold deferred to Phase 7 (folder reserved).

**Verification (2026-11-11)**: Docker stack healthy (postgres:16-alpine +
Mailpit). Alembic baseline `0001_baseline` applied to dev DB; `brightloop_test`
created. `ruff check` clean, `mypy app` clean (10 files), `pytest` 4/4 passed.
Fixes during verification: added `pythonpath = ["."]` + explicit
`asyncio_default_fixture_loop_scope` to pytest config; removed stdlib-only
`add_logger_name` processor from structlog config (incompatible with the
`PrintLoggerFactory` pipeline); fixed import order in the middleware module.
`.gitattributes` (LF enforcement) added post-initial-commit; renormalized here.

---

## Phase 1 - Authentication, RBAC and password reset (2026-11-11)

**Status**: complete. `ruff` clean, `mypy app` clean (23 files), `pytest` 26/26.

**Delivered**
- Migration `0002_users`: `users` (UUID pk, unique lowercased email, Argon2id
  `password_hash`, `userrole` enum admin/staff/customer, is_active, timestamps)
  and `password_reset_tokens` (FK cascade, SHA-256 `token_hash` unique,
  `expires_at`, `used_at`).
- `app/core/security.py`: Argon2id hashing/verify, password policy (8+ chars,
  upper+lower+special, DECISIONS-008), JWT encode/decode, dummy-verify for
  unknown emails (timing uniformity).
- `app/services/email.py`: `EmailSender` protocol; Mailpit SMTP sender in dev,
  in-memory capturing sender under `APP_ENV=test` (assertable in tests).
- `app/core/rate_limit.py`: in-process sliding-window limiter with
  per-endpoint keys (DECISIONS-007); login 5/5min per IP+email, forgot 3/h and
  reset 10/h per IP. Applied in the routers, raising the standard
  `rate_limited` error envelope with `retry_after_seconds`.
- Endpoints: `POST /auth/register` (customer self-signup, 201/409),
  `POST /auth/login` (sets httpOnly SameSite=Lax cookie), `POST /auth/logout`
  (204), `GET /auth/me`, `POST /auth/forgot-password` (always generic 200, no
  enumeration), `POST /auth/reset-password` (single-use via conditional
  UPDATE, 30-min expiry, pending tokens invalidated on reissue,
  DECISIONS-010), admin-only `POST /admin/users` (Literal staff/customer only,
  DECISIONS-009) and `GET /admin/users` (limit/offset).
- `app/api/deps.py`: cookie-based `get_current_user`, `require_roles(...)` RBAC
  factory, `get_email_sender`.
- Tests `tests/test_auth.py` (22): password policy matrix, duplicate email,
  httpOnly cookie set/tamper/logout, generic login errors, reset success +
  single-use + expiry + unknown-token, admin RBAC (403 customer / 401
  anonymous / 422 admin-role creation), list endpoint, login & forgot rate
  limits (429 + retry_after detail).

**Next**: Phase 2 - products, plans, prices and taxes; integer minor-unit
money core (`Money` helpers), catalog CRUD with admin RBAC, plan/price version
seeds for later billing tests.

**Known issues / notes**
- email-validator rejects `.test`/special-use domains; dev/test emails use
  `example.com` and Mailpit receives anything anyway.
- httpx TestClient emits a StarletteDeprecationWarning about httpx2; upstream
  library noise, not actionable yet.

---

---

