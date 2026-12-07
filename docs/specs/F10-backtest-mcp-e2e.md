# F10 Backtest use case and MCP server, end to end

Status: **done** (2026-12-07). Requirements: R5, R8, R9 and the success test. Depends on F06 to F09.

## Goal

The success test: from a running app, one sentence to an LLM produces a validated backtest through MCP, without touching code or the web app. The LLM is the local `qwen3.5:27b` on Ollama (see [development.md](../development.md#llm-tests-local-model)).

## Scope

In: the use cases U1 (`get_guide`), U2 (`list_data`, `download_data`), U3 (`validate_strategy`), U5 (`run_backtest`) and U6 (`get_run`), with an in-memory run registry. The MCP server mounted in the FastAPI app. Short formatters. The wiring in `main.py`. The LLM test harness.
Out: saving runs and strategies to SQLite, search and compare (F11), the overfitting guard and significance (F12), REST routes and the host/origin checks (F13).

## Files

```
backend/pyproject.toml                                   # add mcp
backend/src/papertrading/application/ports.py            # + SandboxPort, SandboxSession
backend/src/papertrading/application/get_guide.py        # U1
backend/src/papertrading/application/strategies.py       # U3 validate (save comes in F11)
backend/src/papertrading/application/run_backtest.py     # U5
backend/src/papertrading/application/runs.py             # U6 get_run, in-memory RunRegistry
backend/src/papertrading/application/jobs.py             # background jobs with max wait
backend/src/papertrading/adapters/outbound/sandbox/session.py   # SandboxPort implementation on the F09 client
backend/src/papertrading/adapters/inbound/mcp/__init__.py
backend/src/papertrading/adapters/inbound/mcp/server.py         # FastMCP, Streamable HTTP, mounted at /mcp
backend/src/papertrading/adapters/inbound/mcp/tools.py
backend/src/papertrading/adapters/inbound/mcp/formatters.py     # short summaries
backend/src/papertrading/main.py                                 # wiring
backend/tests/application/test_run_backtest.py
backend/tests/application/test_strategies.py
backend/tests/adapters/test_mcp_tools.py
backend/tests/llm/__init__.py
backend/tests/llm/harness.py           # MCP client + Ollama tool loop
backend/tests/llm/test_success.py      # marked llm and network
```

## Interfaces

**SandboxPort** (`ports.py`):

```python
class SandboxSession(Protocol):
    params: Mapping[str, object]; warmup: int
    async def step(self, candle: Candle, view: PortfolioView) -> tuple[list[dict[str, object]], list[str]]  # intents, logs
    async def close(self) -> None
class SandboxPort(Protocol):
    async def open(self, code: str, params: Mapping[str, object], symbol: SymbolInfo, seed: int,
                   warmup: Sequence[Candle], limits: Mapping[str, int]) -> SandboxSession   # raises DomainError with the sandbox's code, line and hint
```

**BacktestRequest:** `code: str`, `symbol: str`, `timeframe: str`, `start: int`, `end: int` (ms; also accepted as ISO dates in the tools), `params: dict = {}`, `initial_quote: Decimal = 10000`, `slippage_bps = 2`, `max_volume_pct = None`, `seed = 0`, `name: str | None`.

**RunBacktest.execute(req) -> RunRecord:**

1. Validate the request (timeframe, dates, start before end, symbol exists).
2. `market_data.download` for `[start - 500 candles, end)`. The 500 candles before `start` are the warm-up history.
3. Open a sandbox session with the symbol, seed, warm-up and default limits. A load error ends the run as `failed` with the error.
4. Build `BacktestSettings` with the symbol's fees from the symbol cache and the request.
5. For each candle in `[start, end)`: `view = engine.process(candle)`, then `intents, logs = session.step(candle, view)`, then `engine.submit(intents, candle)`. A strategy error ends the run as `failed`, keeping the partial results.
6. Compute metrics (F07) with `base_asset`/`quote_asset`, `periods_per_year` from the timeframe (crypto: 365 days a year), and the candles.
7. Warnings (simple until F12): fewer than 30 round trips, rejected orders (count and first error), ambiguous candles, a position still open at the end, and "not validated on unseen data".
8. Store the `RunRecord` in the registry: `run_id` (`r-` + 8 hex characters), status (`queued`, `running`, `done`, `failed`), request, params, data fingerprint, metrics, equity curve, orders, fills, rejected, logs, warnings, error, timings.

**Jobs:** `JobRunner.submit(coro, max_wait_s) -> (run_id, finished: bool)`. It waits up to `max_wait_s` (setting `backtest_max_wait_s`, default 600) and otherwise returns the id while the job keeps running. A client disconnect does not cancel the job.

**ValidateStrategy.execute(code, symbol, timeframe, params)**: loads the strategy and runs it on the last 300 stored candles (downloading them if needed), without saving a run. It returns the final parameters, the warm-up, the number of intents, the first 5 rejected intents and any error. Target: under 5 seconds.

**GetGuide.execute()**: the guide text, the supported timeframes, the symbols already stored, and the example names with their code.

**MCP tools** (short descriptions; each result has a short text summary first and structured data second):

| Tool | Arguments | Result summary |
|------|-----------|----------------|
| `get_guide` | none | the guide, plus the examples on request (`include_examples`) |
| `list_data` | none | stored datasets, one line each |
| `download_data` | symbol, timeframe, start, end | candles downloaded, gaps, warnings |
| `validate_strategy` | code, symbol, timeframe, params | ok or the error with its line and hint |
| `run_backtest` | code, symbol, timeframe, start, end, params, initial_quote, seed | summary (below) or the run id if still running |
| `get_run` | run_id, detail (`summary`, `metrics`, `trades`, `logs`) | the requested part, paginated (first 50 trades) |

The **backtest summary** is at most 15 lines: run id and status; symbol, timeframe and period; total return against buy and hold; annual return; max drawdown; Sharpe, Sortino and Calmar; round trips, win rate and profit factor; fees; and the warnings. Errors are formatted as `error <code>: <message> (line N). Hint: <hint>`.

**Portfolio view fix (from F09):** add `base_free` to `PortfolioView` (F06) and to the candle message's portfolio, and make the SDK's `percent` sells use it.

**Wiring:** `create_app()` builds the services (CCXT source, Parquet store, symbol store, sandbox port from `sandbox_address`, registry, jobs) and mounts the MCP app at `/mcp`. `create_app(services=...)` accepts fakes for tests.

**LLM harness** (`tests/llm/harness.py`): it starts the app with uvicorn on a free port and a host sandbox (`python -m pt_sandbox --listen tcp:127.0.0.1:<port>`), connects with the MCP Python client (Streamable HTTP), turns the MCP tools into Ollama tools, and runs a chat loop with `qwen3.5:27b` (`think: false`, `num_ctx` 16384) for at most 25 tool calls. It logs every call and result to `backend/tests/llm/last_run.log`.

## Tasks

1. Builder: use cases, ports and adapters, MCP server and wiring, with unit tests using fakes.
2. Lead: run the LLM success test and judge the transcript.

## Acceptance criteria

- **AC1** With fakes (market data and an in-process sandbox fake running a Python callable), `run_backtest` gives the same result as `run_backtest` in F06 for the same candles and strategy, and the same request twice gives the same fingerprint and metrics.
- **AC2** Failures: an unknown symbol, a bad timeframe, start after end, a strategy syntax error at load, and an exception at candle 50. Each gives a `failed` run or a tool error with code, line and hint, and the app keeps working.
- **AC3** A backtest longer than `max_wait_s` (set to 1 s with a slow fake) returns the run id, and `get_run` later shows `done`.
- **AC4** MCP: an in-process MCP client lists the 6 tools, calls each one against fakes, and gets summaries under the size limits (the backtest summary at most 15 lines and 1,500 characters).
- **AC5** Real (marked `network`): with the host sandbox, `run_backtest` of `examples/sma_cross.py` on BTCUSDT 1h for 90 days finishes in under 60 seconds with metrics.
- **AC6 Success test** (marked `llm` and `network`): given only "Create a momentum strategy for BTCUSDT on 1h candles over the last 90 days, backtest it and tell me how it did.", the local LLM, through MCP only, ends with at least one `done` run, and its final answer quotes numbers that match that run. Up to 3 attempts. The transcript is attached to the Result.
- **AC7** All gates are clean. The architecture test still passes.

## Progress

- 2026-12-07: spec written. Builder started (F09 fix round in parallel; the builder adds `base_free` to the view, and the lead updates the SDK after F09 closes).
- 2026-12-07: built. 617 tests pass; the real SMA backtest over 90 days takes 14.9 s. mcp is pinned below 2.
- Lead fix: dust. Below one lot step, a position now counts as flat. On Binance spot, a buy with the fee in base leaves an unsellable remainder, so round trips never closed ("round trips 0"). Added `dust_qty` in `MetricsInput` (the lot step), used for round trips and time in market.
- The SDK now uses `base_free` for percent sells.
- **Success test passed on the first attempt** (qwen3.5:27b, 116 s, 4 tool calls). Transcript: [transcripts/F10-success-2026-12-07.log](transcripts/F10-success-2026-12-07.log).
- A short tester run (MCP error paths, limits, concurrency) was started.
- Tester (19 tests): all error paths give `error <code>: ... Hint: ...`, and the app keeps working. Long runs return the id, and two runs at once are correct. Two bugs found:
  - A message longer than 1,500 characters lost its hint when cut.
  - `examples/rsi_mean_reversion.py` failed on real data (`percent=100 rounds to zero`). Its stop locked the base, and `cancel_all()` then `sell(percent=100)` in the same candle saw no free base. The example also placed a new stop and a market sell in one candle.
- Lead fixes:
  - `fit_summary` shortens the longest line and always keeps the hint.
  - The SDK frees cancelled orders' funds within the candle.
  - The example (and its copy in the guide) has one exit path per candle.
  - The order and fill dicts sent to the strategy now have exactly the keys the guide lists (`orig_qty`, `executed_qty`, `stop_price`, `symbol`, ...). They had `quantity` before. A contract test checks this.
- `validate_strategy` takes 2.5 s on stored data (target 5); the first call also downloads (about 10 s). Done.

## Result

**Finished:** 2026-12-07.

**How to test it:**

```
uv run pytest backend/tests/application backend/tests/adapters          # fakes, in-process MCP client
uv run pytest -m network backend/tests/network backend/tests/adapters/test_f10_tester.py
uv run pytest -m llm backend/tests/llm -s      # success test on the local model (Ollama, see development.md)
```

**How it was tested:**

- Builder tests for AC1 to AC5 (the same results as the F06 loop, deterministic fingerprints, failures, long runs, the 6 tools, the size limits).
- 19 tester tests through the MCP tools.
- AC5: the real SMA backtest over 90 days takes 13 to 15 s (limit 60).
- **AC6, the success test, passed on the first attempt.** `qwen3.5:27b` got one sentence and, in 4 tool calls (download_data, get_guide, validate_strategy, run_backtest), wrote a momentum strategy, validated and ran it. It reported every number correctly: -14.28% against -40.89% for buy and hold, 50 round trips, 16% win rate, 907 USDT fees. Its reading of the result was honest. It took 116 s. Transcript: [transcripts/F10-success-2026-12-07.log](transcripts/F10-success-2026-12-07.log).
- Bugs found and fixed: dust kept round trips open, the hint was lost when a summary was cut, `cancel_all` then `percent` sell in one candle, and the order/fill dict keys differed from the guide.
- 640 tests pass; ruff and pyright are clean.

**Known limits and notes:**

- `mcp` is pinned below 2 (2.x renamed FastMCP).
- The MCP endpoint is `/mcp/` (with the slash).
- Runs live in memory until F11.
- Warnings are simple until F12.
- The trades page shows "trades 1-50 of N" without saying to use `offset`. Minor; to be revisited with F11's `get_run`.
