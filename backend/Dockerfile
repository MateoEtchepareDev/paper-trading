# Build context: repository root (see docker-compose.yml). Three stages: the web app is built with
# Node, the Python environment is synced with uv, and the runtime image holds only what it runs.

FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
COPY backend/pyproject.toml backend/pyproject.toml
COPY backend/src backend/src
COPY protocol/pyproject.toml protocol/pyproject.toml
COPY protocol/src protocol/src
COPY sandbox/pyproject.toml sandbox/pyproject.toml
RUN uv sync --frozen --no-dev --package papertrading

FROM python:3.12-slim AS runtime
RUN groupadd --gid 10001 pt \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin pt \
    && mkdir -p /run/pt /data \
    && chown 10001:10001 /run/pt /data
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PT_HOST=0.0.0.0 \
    PT_PORT=8710 \
    PT_DATA_DIR=/data \
    PT_SANDBOX_ADDRESS=unix:/run/pt/sandbox.sock
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/backend/src /app/backend/src
COPY --from=build /app/protocol/src /app/protocol/src
COPY examples /app/examples
COPY --from=web /web/dist /app/web/dist
USER 10001:10001
VOLUME ["/data"]
EXPOSE 8710
CMD ["python", "-m", "papertrading"]
