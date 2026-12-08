# Architecture, design patterns and tech stack

Status: **proposal**, pending approval. See [requirements.md](requirements.md).

## Architecture

One application (a modular monolith) plus an isolated sandbox, started with Docker Compose.

```
   LLM / external driver       Browser        Model endpoint (Ollama, cloud API)
    | MCP                         | HTTP                ^ HTTP (agent mode only)
+---v-----------------------------v-------------------|------+
| app container                                       |      |
|   MCP adapter              REST adapter      Model adapter |
|        \                      /                  /         |
|          Application services                              |
|   Engine + Broker | Metrics | Guard | Live runner          |
|   Agent runner | Briefing | Agent limits | Journal         |
|   Sweeps | Alerts and events                               |
|   Wallets | Orders | Live matching (order book) | Bots     |
|   Data adapters   | Storage (SQLite, Parquet)              |
+------------------------+-----------------------------------+
                         | local socket on a shared volume
                         | out: one candle   back: orders
+------------------------v------------------------------+
| sandbox container: strategy code, no network          |
+-------------------------------------------------------+
```

**Key decision:** the engine, broker and data stay in the app. The strategy only receives past candles and returns orders.

- It cannot see future or hidden data (R3, R11).
- It cannot edit its own results.
- The app never needs control of Docker, because the sandbox is already running (R10).
- Live paper orders (manual, LLM or bots) are matched in the app against the live public order book and trades. The sandbox is only used by custom strategies.
- Cost: one message per candle. Fine for daily and hourly data, possibly slow for years of 1-minute data. Measure early.

**Agent mode** ([agent-mode.md](agent-mode.md)) adds no new container. An agent session is a live run whose decisions come from a model instead of the sandbox:
- The **agent runner** wakes sessions on candle closes and events. It builds the **briefing** and calls the model through the model adapter, one call at a time per endpoint. It runs a bounded tool loop whose tools call the same application services as MCP.
- **Agent limits** are a pure domain policy checked in the order path, so they hold for every driver: built-in, n8n, Claude Code or a script.
- The **journal** is written in the same transaction as the orders a decision places.
- External drivers use MCP only; the app never depends on them.

## Design patterns

| Pattern | Use |
|---------|-----|
| Ports and adapters | Core logic does not depend on web, MCP, database or data providers. |
| Service layer | MCP and REST call the same functions, so they behave the same. MCP does not call REST over HTTP. |
| Event-driven loop | The engine processes one candle at a time. |
| Swappable feed and clock | Backtest and live share engine, broker and strategy. Only the candle source changes. |
| Swappable matcher | One order and wallet model. Backtests match against candles, live runs against the order book. |
| Exchange rules as data | Filters, fees, leverage brackets and funding come from market info, not code, so the Binance rules can be updated or swapped. |
| Adapter per data source | Adding a market does not touch the engine. |
| Repository | Database access in one place. |
| State machine | Live runs: starting, running, gap recovery, stopped, failed. Agent sessions: starting, running (idle or thinking), paused, stopped, failed. |
| Policy object | Agent limits: one pure check of an order intent against the session's limits and state, returning a code, a hint and the numbers. Used by every driver. |
| Strategy (pattern) for decision-makers | A live run's decisions come from sandbox code, a model (agent) or a model choosing runs (supervisor). Funds, matching, risk stops and events do not change. |
| Bounded tool loop | The model gets a fixed tool list scoped to its session, with maximum tool calls and time per wake-up; triggers that arrive while it thinks are merged. |

## Tech stack

Each choice is compared with two alternatives. "Why ours" is the deciding reason.

| Area | Choice | Alternative 1 | Alternative 2 | Why ours |
|------|--------|---------------|---------------|----------|
| Language | **Python 3.12** | TypeScript (Node) | Rust | The trading and data libraries (pandas, CCXT, yfinance) are in Python, and LLMs write Python strategies best. Strategies and engine use one language. TypeScript has weak data libraries. Rust is faster but slow to build, and LLMs rarely write strategies in it. |
| Packages | **uv** | pip + venv | Poetry | uv installs Python itself and locks versions in one tool, much faster, and works the same on Windows and in Docker. pip has no real lock file. Poetry is slower and does not manage Python versions. |
| REST API | **FastAPI + Pydantic** | Flask | Django REST Framework | FastAPI is async (needed for the live poller and progress updates), validates types and writes the API docs by itself. The Pydantic models also describe the MCP tools. Flask has no built-in validation or async. Django brings an ORM, an admin and accounts we do not need. |
| MCP | **Official MCP Python SDK, Streamable HTTP** | stdio transport | FastMCP 2 (third-party) | Streamable HTTP lets the MCP server run in the same app process as REST and share the live state. stdio starts one process per client, which cannot see the running app. The official SDK follows the protocol first and has no extra dependency. |
| Engine | **Our own, small and event-driven** | backtesting.py | vectorbt | Only a candle-by-candle engine fits the sandbox protocol, controls look-ahead and serves both backtest and live. backtesting.py has no live mode and uses the AGPL license. vectorbt is vectorised, so strategies see whole arrays and look-ahead is easy. Its license (Commons Clause) limits commercial use. |
| Indicators and data | **pandas, NumPy** | Polars | TA-Lib | LLMs know pandas best, so generated strategies work on the first try more often. Polars is faster, but LLMs make more mistakes with its API. TA-Lib needs a C library and covers only indicators. It can still be offered later in the sandbox. |
| Statistics | **NumPy and the standard library** | SciPy | statsmodels | The deflated Sharpe, t-statistic and bootstrap only need a normal distribution and resampling, which NumPy and `math` already provide. SciPy and statsmodels add large dependencies for a few functions. |
| Database | **SQLite** | PostgreSQL | DuckDB | No server, one file, included in Python, with the transactions needed to process each live candle exactly once. PostgreSQL needs another container and administration. DuckDB is made for analytics and handles many small writes worse. |
| Price data | **Parquet files** | CSV | Candles in SQLite | Columnar and compressed, it keeps types and loads into pandas fast. CSV is large, slow and loses types. SQLite is slower when reading years of candles. |
| Crypto data | **CCXT, public endpoints, websockets for live order book and trades** | Direct Binance API | Paid providers (Kaiko, CoinAPI) | One interface for over 100 exchanges, free and without API keys. A direct API ties us to one exchange. Paid providers cost money and need accounts, which goes against a local, free setup. |
| Stock and ETF data | **yfinance to start** | Alpha Vantage | Tiingo | Free, no key, wide coverage. It is unofficial, so it sits behind a replaceable adapter. Check Yahoo's terms. Alpha Vantage's free tier allows very few requests per day. Tiingo needs an account and a key. |
| Background jobs | **asyncio tasks + a process pool** | Celery + Redis | RQ + Redis | Runs inside the app, with no extra server, enough for one user. Celery and RQ need Redis, another container and more setup. |
| Model client (agent mode) | **Three small httpx adapters: Ollama native chat, OpenAI-compatible chat with tools, and Anthropic messages** | Official `openai` and `anthropic` SDKs | LiteLLM | httpx is already a dependency (webhook), and the three APIs cover Ollama, LM Studio, vLLM, OpenRouter and Claude in about 400 lines we control and test with a fake. Ollama gets its native API because its OpenAI-compatible endpoint ignores the per-request context size. The SDKs add two dependencies that change often, for a small part of their features. LiteLLM covers every provider but is large, changes fast and brings many dependencies. |
| Agent orchestration | **Built-in asyncio runner** | n8n workflows | An agent framework (LangGraph) | It reuses the live-run scheduler, recovery and transactions, keeps prompt and context size under our control for a 16k local model, and is tested in CI with a fake model. n8n is great for changing a pipeline visually and is supported as an optional external driver, but it adds a container, a licence that is not open source, and flows that are hard to test. LangGraph adds a framework for a loop of a few dozen lines. |
| Alerts | **Browser notifications + webhook (httpx)** | Email (SMTP) | Telegram bot | Browser notifications need no setup. A webhook reaches Discord, Slack, Telegram and others through one generic URL. Email needs server credentials. A Telegram bot ties us to one service. |
| Web | **React, TypeScript, Vite** | Svelte | Server-rendered pages (HTMX + Jinja) | Largest ecosystem, and LLMs write it well. react-i18next covers translation. Vite builds static files that the app serves. Svelte is lighter but has fewer chart and table libraries. HTMX is simple but gets awkward for dense, interactive charts and replay. |
| Charts | **TradingView Lightweight Charts** | Apache ECharts | Plotly | Made for candles, small and fast with long histories. Free (Apache 2.0) with attribution. ECharts and Plotly are general-purpose, heavier and slower with many candles. It also draws the equity and drawdown charts. The sweep heatmap and the monthly table are plain HTML and CSS. |
| Translation | **react-i18next** | FormatJS (react-intl) | LinguiJS | The most used, simple JSON files per language, easy for an LLM to edit. FormatJS is more verbose. Lingui needs an extra build step. |
| Quality | **pytest, Ruff, Pyright** | unittest + flake8 + Black | pytest + mypy | pytest has less boilerplate than unittest. Ruff replaces flake8, isort and Black in one fast tool. Pyright is faster than mypy and matches the type checking in VS Code. |
| Packaging | **Docker Compose** | Native installer (PyInstaller) | Podman | The sandbox needs container isolation anyway, and one `docker compose up` starts everything on Windows. An installer cannot isolate strategy code. Podman is less common on Windows and Compose support varies. |

## Folder structure

**Chosen: light hexagonal** (ports and adapters). Dependencies point inward: `adapters` -> `application` -> `domain`. The domain does no I/O. Use cases, data flows and the file list are in [design.md](design.md).

## Translation and themes

Only the web app is translated and themed. No change to the layers.

- The backend sends **codes and raw values** (such as `exit_reason: "stop_loss"` or a warning code with its numbers), never UI sentences, formatted dates or formatted numbers.
- The web app holds the texts (react-i18next: `en` by default, `es` as the only other language) and formats numbers and dates with the browser's `Intl`.
- MCP and API messages for the LLM stay in English.
- Text written by the user or the LLM (strategy names, version notes) is shown as written.
- Theme and language are saved in the browser.

## Rules

- Publish the port only on `127.0.0.1` and check the request host and origin, so other machines and websites cannot control the app.
- The same code, data and parameters give the same backtest result.
- A person can always stop any live run from the web app.
- Put limits on how many live runs can be active at once.
- Agent limits are enforced by code in the order path, never by the prompt. Only the person can loosen them.
- Model API keys stay on the computer, are never returned by the API, and are sent only to their endpoint. Only the briefing, the instructions and the session's own account data go to a model.
- One model call at a time per endpoint by default, because local GPU servers are often shared.

## Alternatives not chosen

- **Existing engine** (backtesting.py, vectorbt, nautilus_trader, LEAN): less to build, but harder to fit the sandbox design, and some have license restrictions or are complex. Verify before ruling out for good.
- **Microservices, message queues, Postgres:** too much for one user on one computer.
