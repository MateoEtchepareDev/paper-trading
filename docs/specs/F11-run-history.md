# F11 Run history, search and compare

Status: **done** (2026-12-07). Requirements: R6 (and R9 for the short outputs). Depends on F10.

## Goal

Every run is saved: code, parameters, data, settings and results. It survives a restart, can be repeated exactly, and can be found and compared by the LLM. Strategies can be saved as named versions and used by name.

## Decisions

- **SQLite from the standard library** (`sqlite3`), one file `data_dir/papertrading.db`, WAL mode, schema version in `PRAGMA user_version` with numbered migrations. Calls run in a worker thread (`asyncio.to_thread`) behind a port, so the application layer stays free of SQL.
- **Code stored once per hash.** Code is kept in a `code` table keyed by its SHA-256, and runs and strategy versions refer to the hash. Identical code is stored once.
- **Summary columns plus a details blob.** The `runs` table has the columns used to search and sort: the key metrics, the run's status and its request. The large parts (equity curve, orders, fills, round trips, rejected, logs) are one zlib-compressed JSON blob in `run_details`, read only by `get_run`.
- **Strategy versions.** `save_strategy(name, code, note)` loads the code in the sandbox first. Saving code identical to the latest version returns that version unchanged. `run_backtest` accepts `strategy="name"` (latest) or `"name@3"` instead of `code`. A run made from raw code records `strategy = null`.
- **Interrupted runs.** On startup, runs still `queued` or `running` are marked `failed` with `run_interrupted` ("the app stopped during the run. Hint: run it again with run_backtest").
- **Repeat.** `get_run(detail="request")` returns the code reference and every argument needed to run it again. A repeated run gets the same fingerprint and metrics (the test proves it).

## Files

```
backend/src/papertrading/application/ports.py               # + RunStore, StrategyStore
backend/src/papertrading/application/runs.py                # RunRegistry backed by RunStore; ListRuns (U7), CompareRuns (U8)
backend/src/papertrading/application/strategies.py          # + SaveStrategy (U4), resolve "name@v"
backend/src/papertrading/application/run_backtest.py        # strategy= support; persist status changes and the result
backend/src/papertrading/adapters/outbound/storage/database.py      # connection, WAL, migrations
backend/src/papertrading/adapters/outbound/storage/run_store.py     # SqliteRunStore
backend/src/papertrading/adapters/outbound/storage/strategy_store.py
backend/src/papertrading/adapters/outbound/storage/memory.py        # in-memory stores for tests
backend/src/papertrading/adapters/inbound/mcp/tools.py      # + save_strategy, list_runs, compare_runs; get_run detail "request"
backend/src/papertrading/adapters/inbound/mcp/formatters.py
backend/src/papertrading/main.py                            # wiring, startup recovery
backend/tests/application/test_run_history.py
backend/tests/adapters/test_sqlite_stores.py
backend/tests/adapters/test_mcp_history_tools.py
```

## Interfaces

**RunStore** (port): `save(record)` (insert or update; called on every status change and at the end), `get(run_id) -> RunRecord | None` (with details), `search(RunQuery) -> (list[RunRow], total)`, `mark_interrupted() -> int`.

**RunQuery:** `symbol`, `timeframe`, `strategy` (name), `status`, `min_round_trips`, `sort` (one of `created`, `total_return`, `sharpe`, `sortino`, `calmar`, `max_drawdown`, `profit_factor`, `win_rate`, `round_trips`; default `created`), `descending` (default true; for `max_drawdown`, the best is the smallest loss), `limit` (default 20, max 100), `offset`. Runs whose sort metric is null are listed last.

**RunRow:** run_id, created, status, strategy and version (or null), symbol, timeframe, start, end, params, total return, buy and hold return, max drawdown, Sharpe, round trips, win rate, profit factor, warnings count.

**StrategyStore:** `save(name, code_hash, note) -> version` (or the existing version when the hash equals the latest), `get(name, version | None) -> StrategyVersion | None`, `list() -> list[StrategySummary]` (name, latest version, versions, last saved). `code_put(hash, code)` / `code_get(hash)`.

Strategy names: 1 to 64 characters, letters, digits, `_` and `-`. Others give `invalid_request` with a hint.

**MCP tools** (9 in total):

| Tool | Arguments | Result summary |
|------|-----------|----------------|
| `save_strategy` | name, code, note? | `saved momentum@3 (params: {...}, warm-up 30)`, or `unchanged: momentum@2 has the same code`, or the load error |
| `run_backtest` | + `strategy` (instead of `code`) | as in F10; exactly one of `code` or `strategy`, otherwise `invalid_request` |
| `get_run` | + detail `request` | the request: strategy or code hash, symbol, timeframe, dates (ISO), params, initial_quote, slippage, seed; plus the code on `include_code=true` |
| `list_runs` | filters and sort above | one line per run (at most 120 characters): `r-1a2b3c4d done momentum@3 BTCUSDT 1h 2026-09-08..2026-12-07 ret -14.3% (bh -40.9%) dd -26.9% sharpe -2.26 trips 50`; then `runs 1-20 of 57; use offset=20 for more` |
| `compare_runs` | run_ids (2 to 10) | a table with one column per run: strategy, symbol and timeframe, period, then each key metric; then `differences:` listing what is not the same (code, params, period, symbol, settings) and `best by sharpe: r-...`. At most 30 lines and 2,500 characters |

`get_run(detail="trades")` also says `use offset=50 for more` when more trades exist (the F10 note).

## Tasks

1. Builder: database and stores, use cases, tools, wiring and recovery, with tests.
2. Tester: a short check through the MCP tools, including a restart.
3. Lead: rerun the F10 success test (regression) on the local model.

## Acceptance criteria

- **AC1** A run saved, the app object rebuilt on the same data folder (a restart), then `get_run` returns the same summary, metrics, trades and logs.
- **AC2** A run left `running` when the app stops is `failed` with `run_interrupted` after the restart.
- **AC3** `save_strategy` twice with the same code returns the same version; changed code gives the next version; broken code is not saved and gives the load error with line and hint. `run_backtest(strategy="name")` uses the latest version, and `"name@1"` the first.
- **AC4** Repeat: run, then `get_run(detail="request")`, then `run_backtest` with those arguments gives the same fingerprint and metrics.
- **AC5** `list_runs` filters by symbol, timeframe, strategy, status and `min_round_trips`; sorts by each sort key with nulls last; paginates with the "use offset" note. 500 stored runs list in under 200 ms.
- **AC6** `compare_runs` with 2 to 10 ids gives the table and the differences within the size limits. An unknown id gives `run_not_found`; one id or more than 10 gives `invalid_request`.
- **AC7** Migrations: a new database is created at the latest version; opening it again does not change it; a database from a newer version gives a clear error at startup.
- **AC8** All gates are clean. The architecture test still passes (no `sqlite3` in the domain or application).

## Progress

- 2026-12-07: spec written. Builder started.
- 2026-12-07: built. 667 tests pass (27 new); 500 stored runs list in about 1 ms. Builder changes, accepted by the lead:
  - RunRow also has Sortino and Calmar.
  - The compare table has "from" and "to" rows (one period row was too wide for 10 runs).
  - Max drawdown is stored negative.
  - `save_strategy` checks loading against BTCUSDT's symbol rules.
  - Startup recovery runs in the app lifespan.
  - `limit` above 100 gives `invalid_request`.
  - Slippage is not a tool argument yet, so repeats use the default 2 bps.
- Tester started, and the lead reran the F10 success test as a regression.
- Tester: 7 checks through the MCP tools, all pass. They cover a restart, interrupted runs, versions, bad names, repeat, sorts with nulls last, paging, compare limits and two runs finishing at once (integrity check ok).
- One observation: `compare_runs` with the same id twice gave a useless table. The lead now rejects duplicate ids with `invalid_request`.
- Regression passed (88 s). The model used the new tools by itself: it called `run_backtest(strategy=...)` before saving, got `strategy_not_found` with the hint "save it with save_strategy first", saved, reran and reported correct numbers. Done.

## Result

**Finished:** 2026-12-07.

**How to test it:**

```
uv run pytest backend/tests/application/test_run_history.py backend/tests/adapters/test_sqlite_stores.py backend/tests/adapters/test_mcp_history_tools.py backend/tests/adapters/test_f11_tester.py
uv run pytest -m llm backend/tests/llm -s     # regression on the local model
```

**How it was tested:**

- 27 builder tests and 7 tester tests, through the MCP tools against a real SQLite file.
- Restart: runs, metrics, trades and logs come back identical. A run interrupted by a stop is `failed` with `run_interrupted` and a hint.
- Strategy versions: unchanged code keeps its version, and broken code is not saved. `name` and `name@v` both work.
- Repeat: the arguments from `get_run(detail="request")` give the same fingerprint and metrics.
- `list_runs`: every sort key, nulls last, filters and paging with "use offset". 500 runs list in about 1 ms.
- `compare_runs`: 2 to 10 runs stay within 30 lines and 2,500 characters; unknown, duplicate or too few or many ids give clear errors.
- Two runs finishing at once leave the database intact.
- LLM regression: passed in 88 s, and the model recovered from an error by following the hint. Transcript: [transcripts/F11-regression-2026-12-07.log](transcripts/F11-regression-2026-12-07.log).
- 674 tests pass; ruff and pyright are clean.

**Known limits and notes:**

- `run_backtest` does not take slippage or a volume cap yet, so repeats use the defaults.
- `save_strategy` loads the code against BTCUSDT's rules, which needs the symbol rules once (from the network on first use).
- The database is `data_dir/papertrading.db`, in WAL mode, with the schema version in `user_version`.
