# n8n as an external driver (F36)

n8n can drive an `external` agent session: a workflow wakes on each event, asks a model, and acts through the app's MCP tools. The built-in runner stays the default, and nothing in the app depends on n8n. Spec: [F36](specs/F36-n8n-driver.md).

The example lives in `examples/n8n/`: `docker-compose.yml` (container `pt-n8n`, volume `pt-n8n-data`, port 5679) and `agent-driver.json` (the workflow).

## Setup

1. Start the app on the host with n8n allowed to reach it:
   `PT_ALLOWED_HOSTS=host.docker.internal uv run python -m papertrading`
   The bind address stays `127.0.0.1`. On Docker Desktop, `host.docker.internal` reaches the host's loopback.
2. Start n8n: `docker compose -f examples/n8n/docker-compose.yml up -d`. Health: `http://127.0.0.1:5679/healthz`.
3. Import the workflow and two credentials with the n8n CLI (copy the files in with `docker cp`, and on Git Bash prefix the commands with `MSYS_NO_PATHCONV=1`):
   - `n8n import:credentials --input=...` with an `openAiApi` credential (`url` = `http://host.docker.internal:11434/v1` for Ollama, key any string) and an `httpBearerAuth` credential (the session token);
   - `n8n import:workflow --input=...` for `agent-driver.json`, then `update:workflow --id=ptAgentDriver01 --active=true` and `publish:workflow --id=ptAgentDriver01`;
   - `docker restart pt-n8n`.
   Without `publish:workflow` the webhook answers 404.
4. Create an `external` session: `POST /api/agents` with `driver: "external"`. Start it paused.
5. Issue its token (admin): `POST /api/agents/{id}/tokens`. The token is shown once. Put it in the `httpBearerAuth` credential.
6. Point the webhook at n8n (admin): `PUT /api/settings/webhook` with `{"url": "http://127.0.0.1:5679/webhook/pt-agent-wake"}`.
7. Add `agent_wake` to the notify rule: `PUT /api/alerts/notify` with the default kinds plus `agent_wake` and `min_severity: "info"`.
8. Set the "From schedule" node's `agent_id` to the session id, then resume the session.

Order matters: a wake stays open until a decision is logged, and wakes that arrive meanwhile merge into it. Starting paused and resuming last avoids losing the first wake. The Schedule node (every 5 minutes) is the fallback that breaks a stall.

## The workflow

1. Webhook trigger (`/webhook/pt-agent-wake`), fed by the app's `agent_wake` events, plus a Schedule trigger as fallback.
2. Set node: takes `agent_id` and the wake text from the event. The app names a session's events `agent:A-xxxxxxxx`, and a batched webhook carries `event.batch` instead of `event`, so the node finds the session's event and strips the `agent:` prefix.
3. IF on `agent_id`: an empty id stops here, so no model is called.
4. AI Agent node with an OpenAI-compatible chat model (Ollama through `/v1`, model `qwen3.5:27b`, Chat Completions mode) and the MCP Client Tool pointed at `http://host.docker.internal:8710/mcp/` with the bearer token. Only the six tools the token allows are offered: `get_briefing`, `get_agent`, `get_orders`, `place_order`, `cancel_order`, `log_decision`.
5. System prompt: read the briefing, act if the setup is clear, and always call `log_decision`.

## Security

- The token is `ptk_...`, stored as a hash, works only on `/mcp` for its own session's `agent_id`, and stops when the session stops or when `DELETE /api/agents/{id}/tokens` is called.
- A request with an allowed host but no valid token gets 401 `token_required`.
- Credentials and the token live in the container volume. Remove them with `docker compose -f examples/n8n/docker-compose.yml down -v`.

## Testing

- Unit and API tests (no Docker needed): `uv run pytest -q backend/tests/adapters/rest/test_f36_tokens.py backend/tests/adapters/rest/test_f36_hosts.py`.
- End-to-end, with Docker running (marker `n8n`, not in the normal run):
  `uv run pytest -m n8n -q -s backend/tests/n8n`
  It starts `pt-n8n` with its volume, imports the workflow, runs the app on the offline market, points the workflow at a scripted OpenAI-compatible server, runs the session for 10 minutes (`N8N_TEST_SECONDS` changes this), and asserts at least 5 decisions, no "Session not found" errors and no broken limits. Teardown removes `pt-n8n` and `pt-n8n-data` by exact name, even on failure. No other container is touched.
- The real-model run (AC4, the lead run) uses the same test in real-model mode. Set these env vars in the shell that runs pytest (PowerShell: `$env:NAME = "value"`):
  - `N8N_REAL_MODEL_URL` (required to enable the mode), the OpenAI-compatible `/v1` URL of the model, e.g. `http://10.1.1.52:11434/v1`. The n8n container reaches a LAN IP directly, so no host rewrite is applied. The fake server is not started.
  - `N8N_REAL_MODEL`, the model name (default `qwen3.5:27b`).
  - `N8N_TEST_SECONDS`, the run length in seconds (default `1800` in real-model mode, `600` otherwise).
  The session's wakes come from the workflow's Schedule node, which fires every 5 minutes. The run asserts at least 1 decision, no "Session not found" in the n8n logs, and no limit or risk-stop refusal in the journal. It then prints each decision (UTC time, action, short reason).
  Command: `uv run pytest -m n8n -q -s backend/tests/n8n` with the variables above set. Fake-model mode is unchanged when `N8N_REAL_MODEL_URL` is unset.
  Teardown removes `pt-n8n` and `pt-n8n-data` as in the fake run. The decisions are also in `GET /api/agents/{id}/journal`.

## Known limits

- The e2e uses the scripted fake model only. The real-model run is manual.
- n8n's execution history lives in the container's database, not in the app.
- The Ollama chat model node named in the spec is replaced by the OpenAI-compatible node, because one node type serves both the real model and the fake.
