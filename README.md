# Paper trading

A paper-trading and backtesting workbench. An LLM (or you) writes a strategy, backtests it on
stored market data, and runs it on live Binance data with virtual money. The app runs on your
computer; there are no servers of ours. The web app, the REST API (`/api`) and the MCP server
(`/mcp`) are all served by one process on port 8710, bound to `127.0.0.1` only.

## Quickstart with Docker

You need Docker (Docker Desktop on Windows or macOS, Docker Engine on Linux).

```
docker compose up -d --build
docker compose ps                     # pt-app should show "healthy" after about 30 seconds
docker compose logs pt-app            # the startup log prints the admin link (with ?token=...)
```

Open the admin link from the log (or `http://127.0.0.1:8710/` and enter the token) to use the web
app. The token is stored in the data volume and stays the same across restarts. Settings that only
the person may change (top-ups, resets, limits) need it.

To stop: `docker compose stop`. To start again: `docker compose start`. Data is kept in the named
volume `pt-app-data`. To erase all paper data, run `docker compose down -v` in this folder; this
removes only the `pt-app` containers, network and volumes.

For a test run with no internet, set `PT_FAKE_MARKET=1` before `docker compose up -d`. The app then
uses an offline test market.

The two services are `pt-app` (the app) and `pt-app-sandbox` (runs strategy code with no network
and no access to the app's data). Strategy code never runs in the app container.

## Quickstart locally (without Docker)

You need Python 3.12 and [uv](https://docs.astral.sh/uv/). Node 22 is needed only to build the web
app.

```
uv sync
cd web && npm ci && npm run build && cd ..   # optional: builds the web app into web/dist
uv run python -m papertrading
```

Open `http://127.0.0.1:8710/`. Without Docker, the strategy sandbox is not available, so backtests
need the sandbox container (`docker compose up -d pt-app-sandbox`) or `PT_SANDBOX_PORT` set to a
sandbox you run yourself. Data goes to `./data` by default (`PT_DATA_DIR`).

## Settings

Set them in the environment (or in `docker-compose.yml`).

| Variable | Default | Meaning |
|----------|---------|---------|
| `PT_HOST` | `127.0.0.1` | Address to listen on. Docker sets `0.0.0.0` inside the container; Compose publishes only `127.0.0.1:8710`. |
| `PT_PORT` | `8710` | Port. |
| `PT_DATA_DIR` | `./data` | Database, candles and the admin token. Docker uses `/data`. |
| `PT_FAKE_MARKET` | `0` | `1` uses the offline test market instead of Binance and Yahoo. |
| `PT_ALLOWED_HOSTS` | empty | Extra host names the app accepts (comma-separated). |

## Connect an MCP client

The MCP server is at `http://127.0.0.1:8710/mcp/` (Streamable HTTP; keep the trailing slash, since
`/mcp` without it returns 405). Start the app first.

Claude Code:

```
claude mcp add --transport http paper-trading http://127.0.0.1:8710/mcp/
```

Other clients that accept remote HTTP MCP servers: use the URL above with transport `http`.
Clients that only speak stdio need a bridge.

The first tool to call is `get_guide`. It explains the strategy format, the available data and the
tools. The LLM can then validate a strategy, run a backtest and read the report in a few calls.

## Check that it works

```
curl http://127.0.0.1:8710/health     # {"status":"ok","version":"0.1.0"}
```

## Tests

```
uv sync
uv run pytest                          # unit tests (no network, no Docker)
uv run ruff check . ; uv run pyright
```

Tests that need the internet, Docker, or a local LLM are marked `network`, `docker` or `llm`, and
are not run by default.

## Project layout

- `backend/`: the app (domain, application, adapters; REST, MCP and web serving).
- `sandbox/`: the strategy runner that runs inside its own container.
- `protocol/`: the message format shared by the app and the sandbox.
- `web/`: the React web app.
- `examples/`: example strategies.
- `docs/`: requirements, architecture, design and the feature specs.
