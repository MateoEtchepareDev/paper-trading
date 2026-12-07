# F13 REST API and host/origin security

Status: **done** (2026-12-07). Requirements: R7 (and the security rules in architecture.md). Depends on F10 to F12.

## Goal

Everything the MCP tools do is also available through a REST API under `/api`, using the same application services, so the web app (later) and scripts can use the platform. Other machines and websites cannot control the app. The actions reserved for the person cannot be done by the LLM through its tools.

## Decisions

- **Same services.** REST routes and MCP tools call the same application use cases; MCP never calls REST over HTTP. REST returns full JSON (the web app needs the data); MCP keeps its short summaries.
- **Host check (DNS rebinding).** Every request (REST and `/mcp`) must have a `Host` of `127.0.0.1`, `localhost` or `[::1]`, with any port, or a host listed in the setting `allowed_hosts`. Otherwise the reply is `421` with `error host_not_allowed`.
- **Origin check (other websites).** A request carrying an `Origin` header must have an origin whose host passes the same check. Otherwise the reply is `403 origin_not_allowed`. Requests without `Origin` (scripts, MCP clients) are allowed. No CORS headers are sent, so other sites cannot read responses.
- **Person-only routes need the admin token.** Changing the holdout share and resetting attempts need it, and so will wallet top-ups and resets, and live-run limits, later. At first start the app creates a random 32-byte token in `data_dir/admin_token` (file mode 600 where supported) and logs one line: `Open the app: http://127.0.0.1:8710/?token=...`. Opening that URL sets an `HttpOnly`, `SameSite=Strict` cookie `pt_admin`, and scripts can send `Authorization: Bearer <token>`. Without it the reply is `401 admin_required` with the hint "open the link printed at startup, in the browser". Reading these settings needs no token.
  - **Threat model:** the token keeps the LLM from changing these values through its tools and from simple HTTP calls. An agent with full shell access to the machine could read the token file. That is outside this protection and is documented as such.
- **Errors** are JSON: `{"error": {"code", "message", "hint", "details"}}`, the same `ErrorInfo` as MCP. Status codes: `invalid_request`, `strategy_*`, `import_not_allowed` and `order_args` give 400; `*_not_found` gives 404; `holdout_period` and `holdout_off` give 409; `admin_required` gives 401; `sandbox_unavailable` and `data_unavailable` give 503; others give 500. A 500 never includes a Python traceback.
- **Backtests are asynchronous.** `POST /api/runs` returns `202` with the run id and status. With `?wait=N` (seconds, at most `backtest_max_wait_s`) it waits like MCP and returns `200` with the run when it is done in time.
- **Docs.** OpenAPI is at `/api/openapi.json` and `/api/docs`. Every route has a summary and response models.

## Routes

| Method and path | Use case | Notes |
|---|---|---|
| GET `/api/guide` | U1 | guide text, timeframes, stored symbols, examples, holdout state |
| GET `/api/data` | U2 | stored datasets |
| POST `/api/data/download` | U2 | body: symbol, timeframe, start, end |
| POST `/api/strategies/validate` | U3 | |
| GET `/api/strategies` | | names, latest version, number of versions |
| POST `/api/strategies` | U4 | body: name, code, note |
| GET `/api/strategies/{name}` | | the versions |
| GET `/api/strategies/{name}/{version}` | | code and params |
| POST `/api/runs` | U5 | body as `run_backtest`; `?wait=` |
| GET `/api/runs` | U7 | query parameters as `list_runs` |
| GET `/api/runs/compare?ids=a,b` | U8 | |
| GET `/api/runs/{id}` | U6 | summary, metrics, request, warnings, status |
| GET `/api/runs/{id}/trades` | U6 | `offset`, `limit` (max 500) |
| GET `/api/runs/{id}/equity` | U6 | `points` (default 1000, max 10000): downsampled evenly, keeping the first, last, minimum and maximum |
| GET `/api/runs/{id}/orders`, `/fills`, `/logs` | U6 | paginated |
| POST `/api/runs/{id}/holdout` | U9 | |
| GET `/api/settings` | | holdout share and cutoffs, attempts epoch, limits; read-only |
| PUT `/api/settings/holdout` | | **admin**; body: `holdout_pct` |
| POST `/api/settings/attempts/reset` | | **admin** |
| GET `/` with `?token=` | | sets the admin cookie and redirects to `/` (the web app comes later; until then `/` shows a short text page with links to `/api/docs`) |
| GET `/health` | | unchanged |

## Files

```
backend/src/papertrading/adapters/inbound/rest/__init__.py
backend/src/papertrading/adapters/inbound/rest/app.py        # router assembly, error handlers
backend/src/papertrading/adapters/inbound/rest/security.py   # host, origin, admin token
backend/src/papertrading/adapters/inbound/rest/schemas.py    # Pydantic request and response models
backend/src/papertrading/adapters/inbound/rest/routes/{guide,data,strategies,runs,settings}.py
backend/src/papertrading/adapters/outbound/admin_token.py    # create and read the token file
backend/src/papertrading/config.py                           # allowed_hosts
backend/src/papertrading/main.py                             # mount REST, middleware, startup log line
backend/tests/adapters/rest/test_rest_*.py
backend/tests/adapters/rest/test_security.py
```

## Tasks

1. Builder: routes, schemas, security and wiring, with tests using the existing fakes.
2. Tester: an attacker's view (hosts, origins, the admin token, error leaks) and a REST and MCP parity check.

## Acceptance criteria

- **AC1** Parity: for the same fakes, REST and MCP give the same run (fingerprint and metrics), the same validation result, the same list and compare contents, and the same error codes.
- **AC2** Host: `Host: evil.com`, `Host: 127.0.0.1.evil.com` and `Host: 192.168.1.5:8710` give 421 on REST and `/mcp`. `localhost`, `127.0.0.1` and `[::1]` with any port pass. A host in `allowed_hosts` passes.
- **AC3** Origin: `Origin: http://evil.com` gives 403 on GET, POST and `/mcp`; `Origin: http://localhost:8710` passes; no `Origin` passes. No `Access-Control-Allow-Origin` header is ever sent.
- **AC4** Admin: the person-only routes without a token give 401; with a wrong token, 401; with the Bearer token or the cookie, they work. The cookie is `HttpOnly` and `SameSite=Strict`. The token file is reused across restarts. The comparison is constant-time (`hmac.compare_digest`). No MCP tool can reach these routes.
- **AC5** Errors: each status code mapping has a test; an unexpected exception gives 500 with `internal_error` and no traceback text; request validation errors give 400 `invalid_request` with the field named.
- **AC6** `POST /api/runs` gives 202 and then the run on `GET`; `?wait=5` with a fast fake gives 200 and the run. The equity downsampling keeps the first, last, minimum and maximum points.
- **AC7** `/api/openapi.json` lists every route with a summary. `/api/docs` loads.
- **AC8** All gates are clean. The architecture test passes (routes call application services only).

## Progress

- 2026-12-07: spec written. Builder started.
- 2026-12-07: built. 824 tests pass. Builder choices, accepted:
  - `strategy_not_found` gives 404.
  - `?wait` above the maximum gives 400.
  - `include_code` on GET run.
  - Money is sent as decimal strings.
  - The access log redacts `token=`.
  - The MCP SDK's DNS check uses our host list.
  - `Services` moved to `services.py`.
- Lead: `no_data` gives 409, not 500.
- Tester (40 attack tests, in-process and against a real server): no bugs. Informational: Referer is not checked; there is no body size cap (a 10 MB body is buffered, then rejected with 400); the Bearer parsing is lenient; with two Host headers, the first wins.
- LLM regression passed (95 s, 7 calls) through the new host check on `/mcp`. Done.

## Result

**Finished:** 2026-12-07.

**How to test it:**

```
uv run pytest backend/tests/adapters/rest
uv run python -m papertrading      # then open the "Open the app" link from the log, and /api/docs
```

**How it was tested:**

- Builder tests for AC1 to AC8:
  - REST and MCP parity on runs, validation, lists, compare and errors.
  - Hosts, origins and the admin token.
  - The status code map, 202 and `?wait`, equity downsampling, and OpenAPI.
- 40 tester attack tests:
  - Host tricks (`localhost.`, `127.1`, `0.0.0.0`, `[::ffff:127.0.0.1]`, `127.0.0.1:8710@evil.com`, empty, 5,000 characters) give 421 on REST and `/mcp`.
  - Origin tricks (`null`, `localhost.evil.com`, `127.0.0.1.nip.io`, `file://`) give 403. No CORS headers are ever sent.
  - The admin token is rejected in the query string, when empty or when wrong. The cookie is blocked behind an evil Origin. A wrong `/?token=` sets no cookie.
  - Malformed JSON, a 10 MB body, negative offsets, huge limits, path traversal and SQL in ids: no 500, no traceback.
- A real server: the checks work outside the test client. The token is in exactly one startup log line, and redacted in the access log.
- LLM regression passed (95 s). Transcript: [transcripts/F13-regression-2026-12-07.log](transcripts/F13-regression-2026-12-07.log).
- 864 tests pass; ruff and pyright are clean.

**Known limits and notes:**

- The admin token protects against the LLM's tools and simple HTTP calls, not against an agent with shell access that can read `data_dir/admin_token`.
- There is no request body size cap yet (local only; low risk).
- Referer is not checked (Origin is), and Bearer parsing accepts a lowercase scheme.
- Money fields in REST are decimal strings.
