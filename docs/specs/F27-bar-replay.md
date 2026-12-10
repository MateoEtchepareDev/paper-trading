# F27 Bar replay

Status: done (2026-12-10). Requirements: R14 ([requirements.md](../requirements.md) R14, "Bar replay"). Depends on F06 (candle matcher and engine), F08 (candle store), F18 to F20 (web shell and chart), F23 (bar magnifier), F26 (order types on the matcher). Parity: [exchange-parity.md](../exchange-parity.md) has no replay row; [design.md](../design.md#8-build-order) lists bar replay under step 10.

## Goal

A TradingView-style bar replay on stored history, so a trader or an agent practises a strategy candle by candle with a virtual wallet, and the result is kept as a run:

- the person (web) or the LLM (MCP) picks a symbol, a timeframe and a start time;
- bars are revealed one at a time, or at a speed, with play, pause, step and jump;
- no future bar reaches the chart, the indicators, the balances or the matcher before its time;
- paper orders placed during the replay fill with the candle matcher (the backtest rules, the bar magnifier optional) on a virtual replay wallet;
- the replay is saved as a run, and an agent can drive it step by step through MCP and REST.

## Rules

- **Cursor.** A replay session has one cursor: the index of the last revealed bar. Everything the session shows or computes uses bars up to the cursor and no later bar.
- **Forward only.** A replay moves forward. A jump to an earlier time is refused (`replay.rewind`). To see an earlier part again, start a new session. This keeps the state simple: nothing is ever undone.
- **Order timing.** An order placed while the cursor is on bar k was placed after bar k closed. It can first fill on bar k+1, which is the first bar revealed after it. A step reveals bar k+1 and runs the matcher on it, in the same order as a backtest.
- **Fills.** The replay uses the same matcher, fee schedule, rounding and settings as a backtest of the same symbol (F06, F03), including `BacktestSettings` and the optional bar magnifier (F23). Limit fills are at the limit price. Fees are as F03 (0.1% in the tests).
- **Wallet.** Each session has its own virtual wallet (`replay wallet`), funded by the person or the agent at start. It never touches the paper account, the live runs or the bots. Balances are exact decimal strings, as in the rest of the app.
- **Data.** Replay reads stored candles from the F08 candle store only. A start time or range with no stored candles is refused (`replay.no_data`), and the person downloads the data on the Data page (F20) first. Smaller candles for the magnifier are read only for the bar being matched, which is already revealed.
- **Not counted.** A replay is not a backtest attempt: it has no strategy search and no guard counts. Its run is kind `replay`, and it is kept out of the overfitting guard (F12) and out of Compare unless the person asks to show it.
- **Limits.** At most 5 open sessions per owner. A step call moves at most 500 bars. A chart call returns at most 200 bars. A session can be stopped once; after that, any action is refused (`replay.closed`).
- **Restart.** Sessions are stored in SQLite. After a restart, the cursor, the wallet and the open orders are restored, and no bar is revealed or filled twice.
- **Speed and play are a client thing.** The backend has no timer. Play in the web calls `step` at the chosen speed. An agent steps by calling `replay_step`.

## Decisions

- **Replay runs no sandbox strategy in this feature.** Orders come from a person (web or REST) or an agent (MCP or REST). A strategy running on replay is left for later, so the no-leak rule is tested on the simpler path first.
- **Indicators** are computed from the revealed bars only, with the existing indicator code (the F30 briefing uses the same functions).
- **One chart, one replay.** The web shows one replay at a time per browser tab; several sessions can exist for the same owner.
- **Save on stop.** Stopping cancels open orders at the cursor's last close, then saves the run: equity curve, trades, fees, the F07 metrics for the revealed period, and the wallet at stop. Nothing is saved while the session is open except the session row.
- **Stop is final.** The cursor is not moved by a stop. A stopped session stays readable.
- **Binance rules.** None are copied: Binance's own replay is a chart feature with no wallet, so the rules above come from the TradingView model and the project's backtest rules.

## Interfaces

Domain (`backend/src/papertrading/domain/replay/session.py`, pure):

```python
@dataclass(frozen=True)
class ReplayCursor:
    bars: tuple[Candle, ...]      # the full stored range, in time order
    revealed: int                 # bars revealed so far (cursor = revealed - 1)

def reveal(cursor: ReplayCursor, count: int) -> ReplayCursor: ...
def visible(cursor: ReplayCursor, limit: int) -> tuple[Candle, ...]: ...   # last `limit` revealed bars
def jump_to(cursor: ReplayCursor, time_ms: int) -> ReplayCursor: ...       # forward only; raises replay.rewind
```

Application (`application/replay.py`, `ReplayService`): `start`, `status`, `step(n)`, `jump(time)`, `bars(limit)`, `place_order`, `cancel_order`, `stop`. Each change runs the matcher on the new bars in order and writes one transaction.

REST (under `/api`): `POST /replay` (start), `GET /replay/{id}`, `POST /replay/{id}/step`, `POST /replay/{id}/jump`, `GET /replay/{id}/bars`, `POST /replay/{id}/orders`, `DELETE /replay/{id}/orders/{order_id}`, `POST /replay/{id}/stop`.

MCP (8 new tools, 32 today, 40 after): `replay_start`, `replay_status` (cursor, wallet, open orders, equity), `replay_step`, `replay_jump`, `replay_bars` (last N bars with the chosen indicators), `replay_place_order`, `replay_cancel_order`, `replay_stop`.

Errors: `replay.rewind`, `replay.no_data`, `replay.closed`, `replay.limit` (5 open sessions), `replay.too_many_bars` (over 500 steps or 200 bars). Wallet and order refusals reuse the existing codes.

## Files

Phase A:

```
backend/src/papertrading/domain/replay/session.py          # cursor, reveal, visible, jump_to
backend/src/papertrading/application/replay.py              # ReplayService
backend/src/papertrading/adapters/outbound/storage/replay_store.py   # sessions, wallet rows (migration 17)
backend/src/papertrading/adapters/inbound/mcp/tools.py      # 8 replay tools
backend/src/papertrading/adapters/inbound/rest/replay.py    # REST routes
backend/tests/domain/replay/test_f27_cursor.py
backend/tests/application/test_f27_replay.py
backend/tests/adapters/rest/test_f27_rest.py
backend/tests/application/test_f27_tester.py                # phase A tester
```

Phase B:

```
web/src/pages/ReplayPage.tsx                # /replay, and the Replay button on Spot and Markets
web/src/components/Replay.tsx               # play, pause, step, speed, jump, progress
web/src/components/CandleChart.tsx          # takes a `revealed` prop (no bar past it is drawn)
web/src/api/replay.ts
web/src/i18n/en.json, es.json               # UI texts
web/e2e/f27-replay.spec.ts
```

## Acceptance criteria

- **AC1** Cursor: the chart, the indicators and the bars endpoint never return a bar after the cursor. A jump backwards is refused.
- **AC2** Order timing: an order placed at the cursor fills only on the next revealed bar, at the matcher's price.
- **AC3** Fills and wallet: the replay wallet matches the backtest wallet on the same bars.
- **AC4** Stop saves a run of kind `replay` with the same metrics as a backtest of the revealed period, and it is not an attempt.
- **AC5** Restart keeps the cursor, the wallet and the open orders, and no bar is revealed or filled twice.
- **AC6** Limits and refusals (5 sessions, 500 steps, 200 bars, no data, closed session).
- **AC7** MCP and REST drive the same session and give the same numbers.
- **AC8** Web (phase B): the replay runs from the form, play is smooth at the chosen speed, the order form and the chart agree, and the page passes axe in both themes, with en and es labels.

## Tests

**Tests A (phase A, by hand):**

Bars, 1-hour BTCUSDT, closes b1 to b5: 60,000; 60,200; 60,400; 60,600; 60,800. Lows and highs are in the fixture where stated.

- **No leak (AC1):** start at b3. The chart returns 3 bars and SMA(3) = (60,000 + 60,200 + 60,400) / 3 = 60,200. Step 1: 4 bars, SMA(3) = (60,200 + 60,400 + 60,600) / 3 = 60,400. Jump to b5 gives 5 bars. A jump to b2 gives `replay.rewind`. A bars request with `to` past the cursor returns bars up to the cursor only.
- **Order timing and fill (AC2, AC3):** at cursor b3, place a limit buy of 0.1 BTC at 60,000. Before the step: USDT free 4,000.00, locked 6,000.00, no fill. Bar b4 has low 59,900 and high 60,650. After the step to b4: one fill at 60,000, fee 0.0001 BTC (0.1% of 0.1), USDT free 4,000.00, BTC free 0.0999, locked 0. Equity at the b4 close (60,600) = 4,000.00 + 0.0999 × 60,600 = 10,053.94.
- **Stop and run (AC4):** stop at b5. Final equity = 4,000.00 + 0.0999 × 60,800 = 10,073.92, a return of +0.74% (0.7392%). The run has 1 trade, fees 6.00 USDT (0.0001 × 60,000), realized P&L 0.00, unrealized 73.92. It is kind `replay` and not counted as an attempt.
- **Restart (AC5):** place the order at b3, restart before any step. After restart the cursor is b3, the order is open and 6,000.00 USDT is locked. Step to b4: one fill, not two.
- **Magnifier (AC3):** with the magnifier on, a bar where a stop and a target both fall is resolved from the 1-minute candles inside that hour only. A store spy shows 60 one-minute reads for that hour and none for a later hour.
- **Limits (AC6):** a 6th open session gives `replay.limit`. `step` with n = 501 gives `replay.too_many_bars`, and a chart of 201 bars the same. A start on a range with no stored candles gives `replay.no_data`. Any call after stop gives `replay.closed`.
- **MCP and REST (AC7):** the same script through MCP tools and REST gives the same balances at each step and the same saved run.

Run: `uv run pytest -q backend/tests -k f27`, then `uv run ruff check .` and `uv run pyright`.

**Tests B (phase B, by hand):** on the offline market (a fixed 10-bar fixture, with the same closes as above for b1 to b5 and then b6 to b10 at 60,900 to 61,800), with page clock control:

- Start a replay from the Spot page at b3: the chart draws 3 candles, and the DOM holds no candle past the cursor.
- Play at 1 bar per second for 3 fake seconds: the cursor moves to b6. Pause: it stays. Space toggles play; the Right arrow steps one bar.
- The order form places a limit buy of 0.1 BTC at 60,000 at b3. After one step the balance shows USDT 4,000.00, and the order list shows it filled.
- Stop, then open the Runs page: a `Replay` run shows return +0.73% and 1 trade, the same as phase A.
- Reload keeps the cursor (b4 after one step).
- Spanish has no English labels on the replay controls; axe finds no violations in light or dark theme.

Run: `cd web; npm run build; npx playwright test e2e/f27-replay.spec.ts`.

## Progress

- Spec written (2026-12-10).
- Phase A built (2026-12-10): cursor domain, ReplayService (state rebuilt from stored events), migration 17, 8 MCP tools (34 to 42) and REST routes in `routes/replay.py`. Gates green: 876 domain, 881 application, 524 passed and 2 skipped for the rest, pyright 0.
- Phase A deviations for the lead: the spec's b5 stop figures are recomputed (10,073.92 and +0.74%, not 10,072.72 and +0.73%); b4 high is 60,650, since 60,500 is below its close; OCO and magnifier fills are not reachable through replay_place_order (single orders only); a stopped replay refuses changes but stays readable.

- Tester (2026-12-10): `uv run pytest -q backend/tests/application/test_f27_tester.py` has 20 tests, and b5 is confirmed at 10,073.92 (+0.74%). The fix for NaN and Infinity inputs adds 21 parametrised refusal cases (REST replay, backtest, bot backtest and top-up; MCP replay, backtest and bot tools), so the file has 41. The shared `finite_decimal` helper in `application/runs.py` refuses them with `invalid_request` and the field name, and the replay service checks finiteness before comparing.

## Result

Finished 2026-12-10. Phase A (backend, MCP, REST) and phase B (web page, fills, reload) are both in.

**How to test**

- Backend: `uv run pytest -q backend/tests/application/test_f27_replay.py backend/tests/adapters/rest/test_f27_rest.py`. The fills rows are checked with hand numbers: a limit buy of 0.1 BTC at 60,000 placed at b3 fills on b4 (time = b4 open), fee 0.0001 BTC. `GET /api/replay/{id}/fills` and the `replay_status` MCP tool (`fill_rows`) list only fills up to the cursor.
- Web: `cd web; npm run build; npx playwright test e2e/f27-replay.spec.ts`, then open `/replay` and start a replay.

**How it was tested**

- Gates after the last edit: `uv run ruff check .` clean; `uv run pytest -q backend/tests/application` 923 passed; the rest of `backend/tests` 525 passed, 2 skipped; `uv run pyright` 0 errors; web `npm run lint`, `npm run typecheck`, `npm test` (410 passed) and `npm run build` green.
- Full e2e in 4 batches, one at a time: 30 + 31 + 19 + 45 = 125 passed, 0 failed, no reruns needed.
- The F27 e2e checks that the fill rows on the page equal `GET /api/replay/{id}/fills`, that a reload with `?replay=` restores the cursor, that Spanish has no English labels, and that axe finds no violations in both themes.

**Known limits**

- A replay takes single orders only: no OCO and no list orders (OTO and OTOCO are not replayed).
- The bar magnifier is a start option on the web and in the API. It resolves only the bar being matched, from smaller candles inside that bar.
- The session limit (5 open replays) is global for the store, not per owner.
- The fill rows are not paginated; a long replay with many fills returns all of them up to the cursor.

