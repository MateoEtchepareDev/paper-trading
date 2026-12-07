# Build context: repository root.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY backend/pyproject.toml backend/pyproject.toml
COPY protocol/pyproject.toml protocol/pyproject.toml
COPY protocol/src protocol/src
COPY sandbox/pyproject.toml sandbox/pyproject.toml
COPY sandbox/src sandbox/src

RUN uv sync --frozen --no-dev --package pt_sandbox

ENV PATH="/app/.venv/bin:$PATH"

CMD ["python", "-c", "import time; time.sleep(1e9)"]
