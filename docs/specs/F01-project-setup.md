# F01 Project setup

Status: **done** (2026-12-07). Requirements: R12 (and the base for all others).

## Goal

A working, empty skeleton of the monorepo: one uv workspace with the backend, the sandbox and the shared protocol package, the quality tools, a health endpoint, an architecture test that enforces the dependency rule, and a Docker Compose skeleton.

## Scope

In: workspace, folders, tooling, settings, health endpoint, architecture test, Compose and Dockerfile skeletons.
Out: any domain logic, MCP, the web app (F18), the sandbox socket (F02).

## Files

```
pyproject.toml               # uv workspace root: members backend, sandbox, protocol; shared dev tools
uv.lock
.python-version              # 3.12
backend/pyproject.toml       # package "papertrading", src layout
backend/Dockerfile
backend/src/papertrading/__init__.py        # __version__ = "0.1.0"
backend/src/papertrading/__main__.py        # runs uvicorn with Settings host/port
backend/src/papertrading/main.py            # create_app() -> FastAPI, GET /health
backend/src/papertrading/config.py          # Settings
backend/src/papertrading/domain/__init__.py
backend/src/papertrading/application/__init__.py
backend/src/papertrading/adapters/__init__.py
backend/src/papertrading/adapters/inbound/__init__.py
backend/src/papertrading/adapters/outbound/__init__.py
backend/tests/conftest.py
backend/tests/test_health.py
backend/tests/test_config.py
backend/tests/test_architecture.py
protocol/pyproject.toml      # package "pt_protocol"
protocol/src/pt_protocol/__init__.py
sandbox/pyproject.toml       # package "pt_sandbox", depends on pt_protocol
sandbox/Dockerfile
sandbox/src/pt_sandbox/__init__.py
docker-compose.yml
```

## Interfaces

**Dependencies.**
- backend: fastapi, uvicorn[standard], pydantic>=2, pydantic-settings, pt_protocol (workspace).
- sandbox: pt_protocol only.
- Dev tools in the root dependency group: pytest, pytest-asyncio, httpx, ruff, pyright.

**Settings** (`config.py`, pydantic-settings, env prefix `PT_`):

| Field | Type | Default |
|-------|------|---------|
| `host` | str | `127.0.0.1` (Compose sets `0.0.0.0` inside the container) |
| `port` | int | `8710` |
| `data_dir` | Path | `./data` |
| `backtest_max_wait_s` | int | `600` |
| `max_live_runs` | int | `3` |
| `llm_url` | str | `http://10.1.1.52:11434` |
| `llm_model` | str | `qwen3.5:27b` |

`get_settings()` is cached.

**Health.** `GET /health` returns `{"status": "ok", "version": "0.1.0"}`.

**Run.** `uv run python -m papertrading` serves the app on host:port.

**Tools config** (in the root `pyproject.toml`):
- Ruff: line length 100, target py312, rules `E,F,I,UP,B,SIM,RUF`. Format with `ruff format`.
- Pyright: `standard` mode, and `strict` for `backend/src/papertrading/domain`.
- Pytest: test paths `backend/tests`, `sandbox/tests`, `protocol/tests` (only those that exist). Markers `network`, `llm`, `docker`. By default `-m "not network and not llm and not docker"`. asyncio mode `auto`.

**Architecture test** (`test_architecture.py`), using `ast` to read imports:
- `papertrading.domain` must not import `papertrading.application`, `papertrading.adapters` or any of: fastapi, starlette, uvicorn, mcp, ccxt, yfinance, httpx, requests, sqlite3, pyarrow, socket, docker.
- `papertrading.application` must not import `papertrading.adapters`.
- The checker is a function `find_violations(package_dir, layer, forbidden) -> list[str]`, also tested on a fake package built in `tmp_path` that contains one bad import (it must be reported).

**Compose** (`docker-compose.yml`):
- Service `app`: builds `backend/Dockerfile`, env `PT_HOST=0.0.0.0`, ports `127.0.0.1:8710:8710` only, volume `ptdata:/data`, volume `ptsock:/run/pt`.
- Service `sandbox`: builds `sandbox/Dockerfile`, `network_mode: none`, volume `ptsock:/run/pt`, read-only root filesystem, memory limit 1g, cpus 1. Command can be a placeholder (`python -c "import time; time.sleep(1e9)"`) until F02.
- Dockerfiles use `python:3.12-slim` and uv. The build context is the repo root so workspace packages can be copied.

## Tasks

1. One builder: everything above.

## Acceptance criteria

- **AC1** `uv sync` at the root succeeds from a clean clone and creates `uv.lock`.
- **AC2** `uv run pytest` passes, with at least: health returns 200 and the JSON above; settings read `PT_PORT` from the environment; the architecture test passes on the real code; the fake-package test reports the bad import.
- **AC3** `uv run ruff check .` and `uv run ruff format --check .` report nothing. `uv run pyright` reports 0 errors.
- **AC4** `uv run python -m papertrading` starts, and `curl http://127.0.0.1:8710/health` returns the JSON above.
- **AC5** Adding a file in `domain/` with `import fastapi` makes the architecture test fail. (The tester checks it, then removes the file.)
- **AC6** `docker compose config` succeeds. In its output the app port is bound to `127.0.0.1`, and the sandbox has `network_mode: none`.
- **AC7** A test marked `network` is not run by plain `uv run pytest`, but is run by `uv run pytest -m network`.

## Test plan

Unit tests for AC2 and AC7. Command checks for AC1, AC3, AC4 and AC6. A temporary-file check for AC5.

## Progress

- 2026-12-07: spec written, built (Haiku builder), tested (Haiku tester), reviewed (lead). Done.

## Result

**Finished:** 2026-12-07.

**How to test it:**

```
uv sync
uv run pytest                 # 9 passed, 1 deselected
uv run pytest -m network      # the marker placeholder test
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run python -m papertrading # then: curl http://127.0.0.1:8710/health
docker compose config ; docker compose build
```

**How it was tested:**

- 9 unit tests: health endpoint, settings from `PT_PORT`, the architecture rule on the real code, and the checker on a fake package (absolute and relative bad imports).
- The tester rebuilt `.venv` from the lock (36 packages), ran every gate (all clean), started the server and called `/health` (200).
- Probe files proved the architecture test fails on `import fastapi` in `domain/` and on an adapters import in `application/`.
- `docker compose config` showed port `127.0.0.1:8710` and sandbox `network_mode: none`. `docker compose build` built both images.
- The lead re-ran pytest, Ruff and Pyright and reviewed every file.

**Known limits:**

- The `network` test is a placeholder until F08 adds real network tests.
- The sandbox runs a sleep command and as root. Hardening and the real server come in F02.
- Root `pyproject.toml` depends on all three workspace packages, so a plain `uv sync` installs everything.
- `graphify-out/` is not in git. Run `graphify update .` to rebuild it.
