# F36 builder notes for docs/n8n.md

Facts verified on the dev host (Windows 10, Docker Desktop 29.6.1) during the F36 build.

## Image and container

- Image: `n8nio/n8n:3.5.4` (the highest stable x.y.z tag on Docker Hub when built; `latest` is not used). The n8n version printed by `n8n --version` is 3.5.4.
- Container `pt-n8n`, volume `pt-n8n-data`, host port 5679 on 127.0.0.1 (container 5678). The editor is at http://127.0.0.1:5679.
- Start: `docker compose -f examples/n8n/docker-compose.yml up -d`. Health: `curl http://127.0.0.1:5679/healthz` returns 200 after about 20 s.
- Stop and remove container and volume: `docker compose -f examples/n8n/docker-compose.yml down -v`.

## Reaching the app from the container (verified)

- On this Docker Desktop host, `host.docker.internal` reaches a server bound to **127.0.0.1 on the Windows host**. A probe from inside the container to a `python -m http.server` bound to 127.0.0.1 returned 200.
- The app therefore keeps `PT_HOST=127.0.0.1` (the default). Start it with `PT_ALLOWED_HOSTS=host.docker.internal`, and the workflow points the MCP node at `http://host.docker.internal:8710/mcp/`.
- The compose file adds `extra_hosts: host.docker.internal:host-gateway` so the same name also works on Linux.
- The app's webhook goes the other way: the app runs on the host, so it posts to `http://127.0.0.1:5679/webhook/pt-agent-wake`.

## Workflow nodes (node types and typeVersion in this image)

| Role | Node type | typeVersion |
|---|---|---|
| Webhook trigger | `n8n-nodes-base.webhook` | 2.3 (responseMode onReceived) |
| Schedule fallback | `n8n-nodes-base.scheduleTrigger` | 1.2 |
| Set (agent_id, text) | `n8n-nodes-base.set` | 3.5 |
| IF on agent_id | `n8n-nodes-base.if` | 2.4 |
| AI Agent | `@n8n/n8n-nodes-langchain.agent` | 3.1 |
| Chat model | `@n8n/n8n-nodes-langchain.lmChatOpenAi` | 1.3 |
| MCP tools | `@n8n/n8n-nodes-langchain.mcpClientTool` | 1.4 (serverTransport httpStreamable, authentication bearerAuth) |

The spec named the MCP node `toolMcp`. In this image the node is `mcpClientTool` (display name "MCP Client Tool").

Credential types:
- OpenAI model: `openAiApi`, fields `apiKey` and `url` (the base URL, which ends in `/v1`).
- MCP bearer: `httpBearerAuth`, field `token`.

## Chat model: Ollama through its OpenAI-compatible endpoint

The workflow uses the **OpenAI Chat Model** node, not the Ollama Chat Model node named in the spec. Ollama serves an OpenAI-compatible API at `/v1`, so the model credential's `url` is `http://host.docker.internal:11434/v1` and the model is `qwen3.5:27b`. The e2e then changes only that URL, to the scripted fake server. Reason: one node type covers both the real model and the fake.

- The node defaults to the **Responses API** (`/v1/responses`). Ollama and the fake speak Chat Completions, so the workflow sets the **top-level** parameter `"responsesApiEnabled": false` (the node reads it with `getNodeParameter`; setting it under `options` has no effect).
- The credential `url` is split by the node: the base is the URL minus its last segment, so keep the `/v1` suffix.

## MCP tools: names and filter (verified)

- n8n prefixes every MCP tool with the node name. The model sees `Paper_trading_tools_get_briefing`, not `get_briefing`.
- The node exposes every tool by default. The workflow sets `"include": "selected"` and `"includeTools": ["get_briefing", "get_agent", "get_orders", "place_order", "cancel_order", "log_decision"]`, which is the same list the session token allows. A smaller tool list also fits the 16k context of the local model.
- Without the filter the model is offered the whole paper-trading tool set. The token gate would refuse most of those calls anyway.

## Debugging a run

- A run that stops with `Max iterations (10) reached` means the model never got a usable tool result. Check that the tool names match the advertised ones, and that the `include` filter names are right.
- Container logs show errors only. The execution record is in `/home/node/.n8n/database.sqlite` (table `execution_entity`, status and `error`; table `execution_data`, the node data). Read it with the sqlite3 module in `/usr/local/lib/node_modules/n8n/node_modules/sqlite3`; `better-sqlite3` is not installed.
- Set the chat model to the fake model's URL and fire one webhook by hand (`curl -X POST http://127.0.0.1:5679/webhook/pt-agent-wake -H 'content-type: application/json' -d '{"text":"manual","event":{"source":"A-xxxxxxxx"}}'`) to test a workflow change in seconds, instead of waiting for a candle.

## Import, activate, publish (CLI, verified)

The container must be running. Pass `--input` paths that exist inside the container (copy the files in with `docker cp`):

```
docker cp creds.json pt-n8n:/tmp/creds.json
docker cp agent-driver.json pt-n8n:/tmp/agent-driver.json
docker exec pt-n8n n8n import:credentials --input=/tmp/creds.json
docker exec pt-n8n n8n import:workflow --input=/tmp/agent-driver.json
docker exec pt-n8n n8n update:workflow --id=ptAgentDriver01 --active=true
docker exec pt-n8n n8n publish:workflow --id=ptAgentDriver01
docker restart pt-n8n
```

- Without `publish:workflow`, the webhook returns 404 (`Cannot POST /webhook/pt-agent-wake`), even though `list:workflow --active=true` shows the workflow.
- On Git Bash, prefix the docker commands with `MSYS_NO_PATHCONV=1`, or Git rewrites `/tmp/...` into a Windows path.
- The credentials file is a JSON array: `[{"id": "ptModelCredential", "name": ..., "type": "openAiApi", "data": {"apiKey": ..., "url": ...}}, {"id": "ptSessionToken", ..., "type": "httpBearerAuth", "data": {"token": ...}}]`. The ids match the workflow's credential references.
- Restart the container after publishing so the triggers register.

## Wiring the app (order matters)

1. Start the app with `PT_ALLOWED_HOSTS=host.docker.internal`.
2. Start a session with `driver: "external"`. A wake-up is sent at each candle close.
3. Issue the session token: `POST /api/agents/{id}/tokens` (admin). Put it in the `httpBearerAuth` credential.
4. Set the webhook (admin): `PUT /api/settings/webhook` with `{"url": "http://127.0.0.1:5679/webhook/pt-agent-wake"}`.
5. Add `agent_wake` to the notify rule: `PUT /api/alerts/notify` with `kinds` (the defaults plus `agent_wake`) and `min_severity: "info"`. `agent_wake` is not in the defaults, so without this no wake reaches n8n.
6. Set the Schedule fallback's `agent_id` (the "From schedule" node) to the session id.

**Why the order matters:** a wake stays open until a decision is logged, and wakes that arrive while one is open merge into it, so they send no new event. If the webhook POST fails (for example n8n is still starting), the app retries 3 times, then drops that wake. Until a decision is made, no new wake is sent. The Schedule fallback (every 5 minutes, with the configured session id) breaks that stall. To avoid losing the first wake, start the session paused, configure n8n, then set the webhook and resume (the e2e does this).

## Security

- The MCP bearer token is `ptk_...`. It is shown once, stored as a SHA-256 hash, and works only for `get_briefing`, `get_agent`, `get_orders`, `place_order`, `cancel_order` and `log_decision`, and only with its own `agent_id`. It stops working when the session stops, or when it is revoked with `DELETE /api/agents/{id}/tokens`.
- A request whose Host is `host.docker.internal` without a valid token gets 401 `token_required`.
- Credentials and the token live in the container volume, which the teardown removes.

## Known limits

- The e2e uses the scripted fake model only. The real-model run (AC4) is the lead's.
- n8n's own execution history is in the container's database; the e2e reads the container log and the model's tool-result stream instead.
