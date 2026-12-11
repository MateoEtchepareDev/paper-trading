# F36 n8n integration (optional external driver)

Status: done (2026-12-10). Requirements: R23, R28 ([agent-mode.md](../agent-mode.md) section 10). Depends on F17 and F31.

## Goal

People who want to change the agent pipeline without code (add a news feed, a Telegram approval step, a sheet log, another model) can drive an `external` agent session from n8n. We ship one working example workflow, a guide, and the two small app changes that a container needs. The built-in runner stays the default; nothing in the app depends on n8n.

## Facts checked (2026-12-08)

- n8n has a built-in **MCP Client Tool** node (`@n8n/n8n-nodes-langchain.toolMcp`) for its AI Agent node, with HTTP Streamable transport and header auth. Community reports mention "Session not found" errors with some servers, so the e2e must cover several tool calls in one run. [Docs](https://docs.n8n.io/integrations/builtin/cluster-nodes/sub-nodes/n8n-nodes-langchain.toolmcp/).
- n8n has an **Ollama Chat Model** node and an **OpenAI Chat Model** node with a configurable base URL, which the e2e uses with a fake server.
- **Licence:** the Sustainable Use License is free for personal and internal use. We ship only a workflow JSON and a compose file that pulls the official image; we bundle no n8n code.
- Docker 29.6 is on the dev host.

## Decisions

- **Session-scoped MCP tokens:**
  - `POST /api/agents/{id}/tokens` (admin) returns a random token once, stored only as a hash; `DELETE` revokes it;
  - tokens end when the session stops;
  - an MCP request with `Authorization: Bearer <token>` may only call `get_briefing`, `get_agent`, `get_orders`, `place_order`, `cancel_order` and `log_decision`, always with that token's `agent_id`. A missing or different `agent_id` is refused (`token_scope`). Every other tool is refused;
  - tokens are never logged or returned again.
- **Container access:** a setting `allowed_hosts` (env `PT_ALLOWED_HOSTS`, default empty) adds hosts such as `host.docker.internal` to the host check. A request whose Host is an added host **must** carry a valid session token. Loopback behaviour is unchanged. The bind address stays 127.0.0.1 unless the person sets `PT_BIND`; the guide explains the Docker Desktop route (`host.docker.internal` reaches the host's loopback on Docker Desktop). The builder verifies it on this host and documents what worked.
- **Example**, under `examples/n8n/`:
  - `docker-compose.yml`: a container `pt-n8n`, its own volume, port 5679 (not the default 5678), no other services. It never touches another n8n instance.
  - `agent-driver.json`, a workflow:
    1. a Webhook trigger (the F17 webhook sends `agent_wake`), plus a Schedule trigger as a fallback;
    2. an IF on `agent_id`;
    3. an AI Agent node with a chat model (Ollama Chat Model by default) and the MCP Client Tool pointed at `http://host.docker.internal:<port>/mcp/` with the bearer token;
    4. a system prompt equivalent to `agent_prompts/v1.md` for external drivers (read the briefing, act, always `log_decision`).
  - `README` steps live in `docs/n8n.md`: start the container, import the workflow, set the credentials, create a session and a token, point the webhook at n8n, watch the journal.
- **Tests:**
  - Unit and API tests for tokens and hosts.
  - An e2e (`backend/tests/n8n/test_n8n_driver.py`, marker `n8n`, not in the normal run):
    - start the compose container and wait for health;
    - import the workflow with the n8n CLI inside the container, and configure it through the n8n REST API;
    - start the app with `PT_ALLOWED_HOSTS=host.docker.internal`;
    - point the workflow at a **fake OpenAI-compatible model server** (scripted: `get_briefing`, then `log_decision`);
    - run a session for 10 minutes on the fake market;
    - stop and remove the container and its volume in teardown, always.
  - The real-model run is done once by the lead.

## Files

```
backend/src/papertrading/application/agent_tokens.py, adapters/outbound/storage/agent_store.py (migration 11)
backend/src/papertrading/adapters/inbound/{mcp/server.py (bearer scope), rest/routes/agents.py, rest/security.py}
backend/src/papertrading/config.py                       # allowed_hosts
examples/n8n/{docker-compose.yml,agent-driver.json}
docs/n8n.md                                              # written by the lead from the builder's notes
backend/tests/... test_f36_*.py ; backend/tests/n8n/test_n8n_driver.py
```

## Acceptance criteria

- **AC1** Tokens:
  - shown once, stored hashed;
  - revoked and ended with the session;
  - a token for session A cannot act on B, and cannot call `start_agent`, settings, live runs, `get_wallet` or any non-listed tool;
  - never in logs (searched).
- **AC2** Hosts:
  - with `PT_ALLOWED_HOSTS` empty, a `host.docker.internal` Host is refused as before;
  - with it set, it needs a valid token, and loopback is unchanged;
  - origin checks are unchanged for the web.
- **AC3** e2e: in a fresh `pt-n8n` container, the example workflow drives an external session for 10 minutes with the fake model, with at least 5 decisions logged through MCP over several tool calls per run (no "Session not found" errors), and no limit broken. The container and its volume are gone after teardown.
- **AC4** Lead run with the real local model (Ollama Chat Model node to the team server, 5m wakes, 30 minutes), with its decisions in the journal. Run once.
- **AC5** The gates are clean; the normal test run does not need Docker.

## Progress

- 2026-12-08: spec written.

- 2026-12-08 builder round 1:
  - session tokens (migration 11 `agent_tokens`), the host and token gate in `rest/security.py` (a token reaches only POST `/mcp` and its own session's tools);
  - `examples/n8n/` (docker-compose with `n8nio/n8n:3.5.4` pinned, the workflow `agent-driver.json`, draft `NOTES.md`) and the e2e `backend/tests/n8n/test_n8n_driver.py` (marker `n8n`);
  - gates green (1,593 backend tests).
  - **e2e failed AC3:** 2 decisions in 10 minutes, where 5 are needed. The first wake reached the model only after 41 s, and its decision was logged after 304 s; wakes merge while one is unanswered, so few webhooks were sent.
  - Finding: `host.docker.internal` reaches services the host binds to 127.0.0.1.
- Lead fix (untested end to end): a token's GET and DELETE on `/mcp` get **405 with `Allow: POST`** instead of 403. Streamable HTTP clients take 405 as "no server stream" and go on with POST, while a 403 reads as a failure. The 41 s before the first model call fits a stall on MCP connect, since the n8n agent lists tools before calling the model.
- **Blocked:** Docker Desktop does not start ("Docker Desktop is unable to start"), so the e2e cannot run.
  - Next: start Docker, check that `docker ps -a --filter name=pt-n8n` and `docker volume ls --filter name=pt-n8n` are empty (remove only those exact names), then run `uv run pytest -m n8n -q -s backend/tests/n8n`.
  - If it is still slow, time each MCP request in the app log.
  - Then write `docs/n8n.md` from `examples/n8n/NOTES.md`, and do the AC4 lead run.

## Result

Done (2026-12-10). AC3 and AC4 pass.

- **AC4 (real model, lead run, 2026-12-10):** qwen3.5:27b on the team Ollama server (http://10.1.1.52:11434/v1), run for 1866 s. 34 decisions, all hold (the offline market is flat, RSI 50). 29 `agent_wake` events and 35 successful n8n executions, with 0 "Session not found". The pt-n8n container and volume were removed afterwards.
- **AC3 (earlier e2e, 2026-12-08):** the failure and fix are described below.

- Root cause of the failed wakes: the app names a session's feed events `agent:A-xxxxxxxx`, and a batched webhook has `event.batch` instead of `event.source`. The workflow's Set node passed the value through, so the IF node (`startsWith "A-"`) stopped every webhook wake before the model. Fix: the Set node finds the session's event in the webhook body and strips the `agent:` prefix (`examples/n8n/agent-driver.json`, `docs/n8n.md`).
- The e2e failure message now includes the app feed event counts by kind and the n8n execution counts by status.
- e2e run (1 of 2, passed): 12 decisions, 25 tool calls, 0 "Session not found", 10 `agent_wake` events, 13 n8n executions (all success). Container and volume removed by teardown. Runtime 647 s.
- Gates: ruff clean; `pytest -k "agent or wake or webhook or f36"` 255 passed; pyright 0 errors; graphify updated.
