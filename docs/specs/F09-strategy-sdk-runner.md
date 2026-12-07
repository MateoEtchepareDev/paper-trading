# F09 Strategy SDK, sandbox runner and strategy guide

Status: **done** (2026-12-07). Requirements: R2, R9, R10. Depends on F02 (protocol, server) and F06 (intents, PortfolioView).

## Goal

One simple, documented way to write a strategy that an LLM gets right on the first try, running inside the sandbox with time and memory limits, with errors that say which line failed and how to fix it. Plus the guide the LLM reads, and two example strategies.

## Decisions

- **Same user for server and runner.** The container is the security boundary (no network, read-only, no capabilities, uid 10001). Strategy code runs in a **child process per session** with resource limits, so a crash or a runaway loop never takes down the server. With `cap_drop: ALL` a second uid is not possible, and it is not needed. Compose adds `restart: unless-stopped` for the sandbox. (Closes the F02 note.)
- **Fast arrays first, pandas on request.** The context gives NumPy arrays of recent candles (fast). `ctx.df()` builds a pandas DataFrame only when called.
- **Sizing helpers in the SDK.** The SDK knows the symbol's filters and the portfolio, so `percent` and `quote` sizes are turned into valid quantities (rounded down to the step) before the intent leaves the sandbox. The app still validates everything (F03).
- **Deterministic.** `random` and `numpy.random` are seeded from the run's `seed` parameter.

## Strategy format

```python
from pt_sdk import Strategy, Context


class SmaCross(Strategy):
    params = {"fast": 10, "slow": 30, "risk_pct": 95}  # defaults; types come from the defaults
    warmup = 30  # candles needed before on_candle is called

    def on_candle(self, ctx: Context) -> None:
        fast = ctx.close[-self.p.fast :].mean()
        slow = ctx.close[-self.p.slow :].mean()
        if fast > slow and ctx.position == 0:
            ctx.buy(percent=self.p.risk_pct)
        elif fast < slow and ctx.position > 0:
            ctx.sell(percent=100)
```

- One class that subclasses `Strategy`. Optional `params`, `warmup` (default 0), `on_start(ctx)`, `on_candle(ctx)` (required), and `on_fill(ctx, fill)`.
- `self.p` gives the parameters as attributes (defaults overridden by the run's parameters; unknown names or wrong types are an error at load).
- **Context:** `ctx.time` (ms), `ctx.open/high/low/close/volume` (NumPy arrays of the last `max_lookback` candles, default 500, newest last), `ctx.df()` (pandas DataFrame with the same data, indexed by UTC time), `ctx.position` (base total), `ctx.cash` (quote free), `ctx.equity`, `ctx.open_orders`, `ctx.fills` (new since the last candle), `ctx.rejected` (errors from the last candle's orders), `ctx.symbol` (base, quote, tick, step, min_notional), `ctx.state` (a dict kept between candles), `ctx.log(msg)` (kept, max 200 lines per run).
- **Orders:** `ctx.buy(...)` and `ctx.sell(...)` with exactly one size: `quantity=`, `quote=` (market buys only, like Binance), or `percent=` (of free quote for buys, of free base for sells). Order type by arguments: no price → MARKET; `price=` → LIMIT (`maker=True` → LIMIT_MAKER); `stop=` → STOP_LOSS (with `price=` → STOP_LOSS_LIMIT); `take_profit=` → TAKE_PROFIT (with `price=` → TAKE_PROFIT_LIMIT); `trailing=` in bips (with or without `stop=` as activation). `tif=` GTC, IOC or FOK. Each call returns a local id. `ctx.cancel(order_id)` and `ctx.cancel_all()`. Orders go out as F06 intents after `on_candle` returns.
- Allowed imports: the standard library (except `os`, `subprocess`, `socket`, `ctypes`, `multiprocessing`, `threading`), `math`, `numpy`, `pandas`. Others give `import_not_allowed` at load. (This is a correctness guard, not the security boundary.)

## Files

```
sandbox/pyproject.toml                       # add numpy, pandas; new package pt_sdk
sandbox/src/pt_sdk/__init__.py               # Strategy, Context, Params
sandbox/src/pt_sdk/context.py                # Context, order helpers, sizing
sandbox/src/pt_sandbox/runner.py             # child process: load code, run on_candle, limits
sandbox/src/pt_sandbox/loader.py             # compile, import guard, find the class, check params
sandbox/src/pt_sandbox/server.py             # use the runner per session; keep builtin "builtin:echo" for the benchmark
protocol/src/pt_protocol/messages.py         # load: + symbol, seed, limits; candle: + portfolio view; orders: intents; + log lines
backend/src/papertrading/adapters/outbound/sandbox/client.py   # updated messages
backend/src/papertrading/guide/strategy_guide.md
examples/sma_cross.py
examples/rsi_mean_reversion.py
sandbox/tests/test_loader.py
sandbox/tests/test_runner.py
sandbox/tests/test_sdk.py
sandbox/tests/strategies/                    # small good and broken strategies for tests
backend/tests/docker/test_strategy_docker.py # marked docker
docker-compose.yml                           # restart: unless-stopped for sandbox
```

## Interfaces

**Protocol changes.**
- `load` gains `symbol: dict` (base, quote, tick, step, min_qty, min_notional), `seed: int`, `limits: dict` (`candle_timeout_ms` default 2000, `load_timeout_ms` default 5000, `memory_mb` default 512, `max_lookback` default 500) and `warmup: list[candle]` (history before the first candle).
- `ready` gains `params: dict` (the final parameters) and `warmup_needed: int`.
- `candle` gains the portfolio view: `position`, `cash`, `equity`, `open_orders`, `fills`, `rejected`.
- `orders` carries `intents: list[dict]` (F06 format) and `logs: list[str]`.
- `error` codes added: `strategy_syntax`, `strategy_no_class`, `strategy_params`, `import_not_allowed`, `strategy_exception`, `strategy_timeout`, `strategy_memory`, `order_args`. `line` is the line in the strategy file, and the `hint` is short and concrete (for example: "`ctx.buy` needs exactly one of quantity, quote, percent").

**Runner.** The server starts `python -m pt_sandbox.runner` per session and talks to it over stdin/stdout with the same framing. It sets `RLIMIT_AS` to `memory_mb` and `RLIMIT_CPU` as a backstop, and enforces `candle_timeout_ms` with a wall-clock timeout from the server (kill the child, reply `strategy_timeout`). After an error the session is over. Tracebacks are trimmed to frames in the strategy file.

**Guide** (`strategy_guide.md`): at most 2,500 words, written for an LLM with a 16k context. It covers the format, the context and the order API, how fills work (next open, strictly-through limits, stops, slippage and fees, Binance filters), the common mistakes and their error codes, two short examples, and the note that testing many versions on the same history can look good by luck, with the holdout as the user's choice. It is read by `get_guide` (F10).

## Tasks

1. Builder A: protocol changes, SDK, loader, runner and server, with their tests.
2. Builder B (after A): client update, guide, examples, Docker test and Compose.

## Acceptance criteria

- **AC1** The two examples load, report their final parameters, and produce intents over 300 generated candles. `percent` and `quote` sizes come out rounded to the step and valid under the F03 filters.
- **AC2** Each error code has a test strategy that triggers it, with the right `line` and a hint. The server keeps serving after each one.
- **AC3** An infinite loop in `on_candle` is stopped within `candle_timeout_ms` + 500 ms. Allocating 2 GB fails with `strategy_memory`. Neither affects other sessions.
- **AC4** The same strategy, parameters, seed and candles give the same intents twice (a strategy using `random`).
- **AC5** `ctx.df()` matches the arrays, and the arrays never contain the candle after the current one (no look-ahead).
- **AC6** (docker) The SMA example runs over 8,760 candles through the Unix socket at 1,000 or more candles per second. The rate is recorded.
- **AC7** The guide is under 2,500 words and every API name in it exists in the SDK (a test extracts `ctx.*` names from the guide and checks them).
- **AC8** All gates are clean.

## Test plan

Unit tests run the runner as a subprocess on the host (TCP). On Windows, where `resource` is not available, the rlimit tests are skipped and covered by the Docker test. A Docker test covers AC3 and AC6 in the real container.

## Progress

- 2026-12-07: spec written. One builder started for both tasks (F06 tester running in parallel).
- 2026-12-07: built. 548 tests pass, including 6 Docker tests; 1,521 candles per second in Docker for the SMA example (target 1,000). Builder choices:
  - Built-in strategies use the `builtin:` prefix.
  - The memory limit is measured after numpy and pandas are imported.
  - The child's stdout is redirected, so a strategy's `print` cannot break the protocol.
  - Local order ids are `s<n>`.
- Lead noted that `percent` sells use the total base (including locked funds); the portfolio view needs `base_free` (added to the F10 scope). The lead fixed a type error in the F08 tester's file. Tester started.
- 2026-12-07: tester wrote 4 strategies from the guide alone (EMA with pandas, a breakout with stops, DCA, a trailing exit), and all ran. Error messages give the right line and a hint. 32 tests added.
- Bugs found:
  - stop + take_profit in one call dropped the stop silently.
  - `maker=True` with a stop made a LIMIT_MAKER with a stray stop.
  - A wrong tif error message.
- Guide gaps: fill dict keys, exits, minimum sizes.
- Lead decision: stop + take_profit in one call = an OCO intent.
- Fix round 1 sent to the builder: the 3 bugs, sizes below the minimum give `order_args`, the class line for `strategy_no_class`, a/an grammar, and the guide sections.
- 2026-12-07: fix round 1 done (13 regression tests). Docker 8/8, 1,562 candles per second. The lead switched `percent` sells to the free base (`ctx.position_free`, fed by F10's `base_free`) and updated the guide. Done.

## Result

**Finished:** 2026-12-07.

**How to test it:**

```
uv run pytest sandbox/tests protocol/tests backend/tests/adapters
uv run pytest -m docker            # limits in the real container and throughput, ~1 to 8 min
```

**How it was tested:**

- Builder tests for every acceptance criterion, plus 32 tester tests.
- The tester wrote 4 strategies as an LLM would, from the guide alone (EMA with pandas, a breakout with stops, DCA with `quote=50`, a trailing exit with an activation stop). All loaded and produced valid intents.
- Every error code was triggered, with the right line and a hint. Examples: `import_not_allowed | line 3 | import of 'requests' is not allowed`, and `strategy_params | unknown parameter 'fsat'` with the hint "known parameters: fast, ratio".
- Limits: an infinite loop is stopped within the timeout, and a 2 GB allocation gives `strategy_memory` in Docker; a new session works after each. The same seed gives the same results. No look-ahead in the arrays or `ctx.df()`. `print()` is safe. State and logs (capped at 200) work.
- Fix round 1 (13 regression tests): stop + take_profit in one call is now an OCO intent (it used to drop the stop), `maker=True` with stops is rejected, the tif message is fixed, sizes below `min_qty`/`min_notional` give `order_args` with the smallest valid quantity, `strategy_no_class` gives the class line, a/an grammar is fixed, and the guide has sections on fill keys, exits and minimum orders.
- Speed: 1,521 to 1,562 candles per second for the SMA example over 8,760 candles in Docker (target 1,000).

**Known limits and notes:**

- On Windows the memory limit is not applied (no `resource` module). It is covered in Docker, which is where users run it.
- The import guard is a correctness aid. The container is the security boundary.
- Built-in test strategies use the `builtin:` prefix.
- The guide is 1,731 words.
