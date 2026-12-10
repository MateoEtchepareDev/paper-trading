# F29 Docker packaging, README and clean-install test

Status: **todo**. Requirements: R12.

## Goal

One `docker compose up` starts the app (REST, web and MCP) and its sandbox on a clean machine, with data kept in a named volume. A README explains the Docker and local quickstarts and how an MCP client connects. A clean-install test proves it on the built images.

## Scope

In: multi-stage image (web build, then Python 3.12 slim runtime with uv), `docker-compose.yml` with services `pt-app` and `pt-app-sandbox`, `.dockerignore`, `README.md`, a healthcheck, and the clean-install run.
Out: publishing images, TLS, a reverse proxy, remote hosting, any new REST route.

## Files

```
backend/Dockerfile            # multi-stage: node web build, python runtime (rewritten)
sandbox/Dockerfile            # unchanged
docker-compose.yml            # name pt-app; services pt-app, pt-app-sandbox; volumes pt-app-data, pt-app-sock
.dockerignore                 # new
README.md                     # new: quickstart (Docker and local), MCP client connection
docs/specs/F29-docker-packaging.md  # this spec, with Result
docs/status.md                # F29 done, Now = next feature
```

## Interfaces

- Image `pt-app:0.1.0`: serves `/api` (docs at `/api/docs`), `/mcp` (Streamable HTTP), `/health`, and the web app at `/` from `/app/web/dist`. Port 8710.
- Image `pt-app-sandbox:0.1.0`: unchanged sandbox server on `unix:/run/pt/sandbox.sock`.
- Compose: `pt-app` publishes `127.0.0.1:8710:8710` only. Env: `PT_HOST=0.0.0.0`, `PT_PORT=8710`, `PT_DATA_DIR=/data`, `PT_SANDBOX_ADDRESS=unix:/run/pt/sandbox.sock`, `PT_FAKE_MARKET=${PT_FAKE_MARKET:-0}`.
- Healthcheck: `python -c` GET `http://127.0.0.1:8710/health`.
- Docker object names: project `pt-app`, containers `pt-app` and `pt-app-sandbox`, network `pt-app_default`, volumes `pt-app-data` and `pt-app-sock`, images `pt-app` and `pt-app-sandbox`. Nothing else is touched.

## Tasks

1. Dockerfile: `web` stage (node 22 slim, `npm ci`, `npm run build`); `build` stage (python 3.12 slim, uv, `uv sync --frozen --no-dev --package papertrading`); `runtime` stage (non-root uid 10001, copies `.venv`, `backend/src`, `protocol/src`, `examples`, `web/dist`).
2. docker-compose.yml and .dockerignore as above (no secrets, no `.env` in the image).
3. README.md: Docker quickstart, local quickstart (`uv sync`, optional `web` build, `uv run python -m papertrading`), where the admin link is printed, MCP URL `http://127.0.0.1:8710/mcp` and a Claude Code command to add it, how to reset data (named volume).
4. Clean-install test (below), results written into Result.

## Acceptance criteria

- AC1: `docker compose config` shows project `pt-app`, both services, the volumes `pt-app-data` and `pt-app-sock`, and port `127.0.0.1:8710`.
- AC2: `docker compose build` succeeds from a clean state (no cached web or python layers reused from other projects).
- AC3: With `PT_FAKE_MARKET=1`, `docker compose up -d` makes `pt-app` healthy within 60 s.
- AC4: `GET /health` returns `{"status":"ok"}` and `GET /` returns 200 with HTML from the built web app.
- AC5: One MCP tool call over `/mcp` returns a normal result (no error).
- AC6: After `docker compose restart pt-app`, the data survives: the admin token file in `/data` is unchanged and a value saved before the restart is still there.
- AC7: The clean-install cleanup removes only `pt-app*` containers, images, networks and volumes. Afterwards `docker ps -a`, `docker images` and `docker volume ls` show no `pt-app` objects, and every other project's objects are unchanged.
- AC8: The README commands match what was run.

## Test plan

- AC1: `docker compose config`.
- AC2: `docker compose build --no-cache pt-app pt-app-sandbox`.
- AC3: `PT_FAKE_MARKET=1 docker compose up -d`, then `docker inspect --format "{{.State.Health.Status}}" pt-app`.
- AC4: `curl` to `/health` and `/`.
- AC5: a short Python script in the scratchpad, run with the project venv, using the `mcp` client.
- AC6: read `/data/admin_token` with `docker compose exec`, restart, compare; repeat the saved-value check through MCP.
- AC7: `docker compose down -v --rmi local` (scoped to project `pt-app` only), then list `pt-app` objects and compare other objects before and after.
- Gates: `uv run ruff check .`, `uv run pytest -q backend/tests/adapters`, `uv run pyright`, each in the foreground.

## Known limits

- The health route is `/health` (as in F01). There is no `/api/health`; adding one would be a Python change, so the test uses `/health`.
- The image is not published; users build it locally.

## Result

(filled in after the test)
