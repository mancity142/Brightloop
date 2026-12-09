# Multi-stage build: uv installs the locked dependency set into /app/.venv,
# the runtime stage copies only the venv + application code and runs as a
# non-root user. Compose overrides the command for migrations/seed.
FROM python:3.13-slim AS builder

ENV PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_COMPILE_BYTECODE=1
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.13-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
RUN groupadd -r brightloop && useradd -r -g brightloop brightloop

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

RUN chown -R brightloop:brightloop /app
USER brightloop

EXPOSE 8000
# --proxy-headers: the compose frontend tier reverse-proxies /api to this
# container (DECISIONS-026), so rate limiting must see the real client IP
# from X-Forwarded-For, not the proxy's IP. Trusting forwarded headers is
# safe only while the backend is not exposed directly to untrusted clients
# (see DECISIONS-031).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
