# Build context: repository root.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

RUN groupadd --gid 10001 pt \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin pt \
    && mkdir -p /run/pt \
    && chown 10001:10001 /run/pt

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY backend/pyproject.toml backend/pyproject.toml
COPY protocol/pyproject.toml protocol/pyproject.toml
COPY protocol/src protocol/src
COPY sandbox/pyproject.toml sandbox/pyproject.toml
COPY sandbox/src sandbox/src

RUN uv sync --frozen --no-dev --package pt_sandbox

ENV PATH="/app/.venv/bin:$PATH"

USER 10001:10001

CMD ["python", "-m", "pt_sandbox", "--listen", "unix:/run/pt/sandbox.sock"]
