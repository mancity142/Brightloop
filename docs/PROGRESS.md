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

---

