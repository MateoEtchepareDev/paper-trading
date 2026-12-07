# F30 Market briefing

Status: todo. Requirements: R24 (agent mode, [agent-mode.md](../agent-mode.md#5-market-briefing-r24)). Depends on F14, F15 and F19 (the exchange candles route and tickers).

## Goal

One compact, deterministic text that gives a model what it needs to reason about a market in one look, within a token budget that fits a 16k-context local model. It is used by the agent runner (F32), by external drivers (F31) and by the LLM in strategy research. This feature adds `get_briefing` for symbols. Session-specific sections (budget, limits headroom, past decisions) come with F31.

## Decisions

- **Inputs:**
  - **Closed candles** for the wake timeframe plus 1h, 4h and 1d, from the exchange candles source used by F19. The forming candle is never used, so the same inputs always give the same text.
  - The **latest book snapshot** (20 levels) and the **last 5 minutes of trades** from the F14 stream. If the stream has nothing for the symbol, the briefing subscribes, waits up to 3 s, and otherwise says "book: not available yet".
  - **24-hour statistics** from the F15 ticker service.
  - The **paper account** (spot wallet, open orders, position and average entry from F15) when `account=true`.
- **Indicators**, in the domain, in pure Python (no NumPy in the domain, per the architecture test), on floats, for display only:
  - EMA 20/50/200, RSI 14 (Wilder), MACD 12/26/9 (line, signal and histogram), ATR 14 (Wilder), Bollinger 20/2 width %, volume against its 20-candle average.
  - The trend per timeframe: up if EMA20 > EMA50 and the close is above EMA20, down if the mirror holds, flat otherwise.
  - Levels: prior day high and low, and the 7-day high and low (from the 1d candles).
  - Each is checked against a NumPy or pandas reference in tests, to 1e-9 relative.
- **Order book summary:**
  - spread, and spread %;
  - the bid/ask quantity ratio over the top 10 levels;
  - the largest level within ±1% of mid on each side ("walls"), shown only if it is at least 3 times the median level size;
  - taker buy share of the last 5 minutes of trades.
- **Format:** the layout in agent-mode.md section 5. Prices are rounded to the symbol's tick and quantities to its step. Percentages have 2 decimals and indicator values 1 or 2. Times are UTC, and every number carries its unit.
  - Sections, in this order: header, market, trend, momentum, volume, book, last closes, levels, account, open orders.
  - "Last closes" lists the last 12 wake-timeframe candles as % changes.
- **Budget:** `max_tokens` defaults to 2,500, with a range of 300 to 6,000. Tokens are estimated as characters / 3.6, a conservative figure for these number-heavy texts. When the text is over budget, sections are dropped from the end in this order: open orders detail, levels, last closes, volume, then momentum. Each drop is noted on the last line ("cut: levels, last closes"). Market, trend and account are never cut.
- **Symbols:** 1 to 3 per call, each with its own market sections and a shared account section. Unknown symbols give `unknown_symbol` with a hint.
- **`detail`** (optional): `candles` (up to 48 rows of one timeframe), `book` (10 levels a side), `trades` (the last 20) or `orders`. It returns only that section in full, within the budget.
- **Speed:** candles are cached per symbol and timeframe until the next close. A briefing for 1 symbol must take under 1.5 s warm, without counting the first book wait.
- **Surfaces:** MCP `get_briefing(symbols, timeframe="15m", account=true, detail?, max_tokens?)`, and REST `GET /api/briefing` with the same parameters, returning the text plus the structured values (for the web and tests). `get_guide` lists it under Agents.

## Files

```
backend/src/papertrading/domain/agent/indicators.py   # EMA, RSI, MACD, ATR, Bollinger, trend, levels (pure)
backend/src/papertrading/domain/agent/briefing.py     # sections, formatting, budget and cutting (pure)
backend/src/papertrading/application/briefing.py      # gathers candles, book, trades, ticker and account; cache
backend/src/papertrading/adapters/inbound/mcp/agent_tools.py   # get_briefing
backend/src/papertrading/adapters/inbound/rest/routes/briefing.py
backend/tests/domain/agent/, backend/tests/application/test_f30_briefing.py, backend/tests/adapters/test_f30_mcp.py
backend/tests/llm/test_briefing_scenario.py           # AC7
```

## Tasks

1. Builder: indicators, briefing, service, tool and route, with tests.
2. Tester: indicator correctness on real recorded candles, budget and cutting edge cases, determinism, and stream-less symbols.

## Acceptance criteria

- **AC1** The indicators match NumPy or pandas references to 1e-9 relative on 1,000 recorded candles, and handle short histories with "n/a" (for example EMA200 with 150 candles).
- **AC2** Determinism: the same candles, book and account give byte-identical text. A forming candle never changes it.
- **AC3** Budget: every output is at most `max_tokens` × 3.6 characters. Sections are cut in the stated order and the cut is noted. Market, trend and account always remain. At 300 tokens it still gives a valid header and market line.
- **AC4** The values shown equal the structured values. Prices are on tick and quantities on step. The account section equals `get_wallet`, `get_orders` and `get_positions`.
- **AC5** Errors: unknown symbol, more than 3 symbols, a bad timeframe or a bad detail give codes and hints. A missing book says "not available yet" instead of failing.
- **AC6** Speed: under 1.5 s warm for 1 symbol, and under 3 s for 3 symbols (fake sources in tests; one network test with real Binance).
- **AC7** LLM test (local qwen3.5:27b, one at a time): asked "Give me a briefing on BTCUSDT and tell me if the 1h trend is up, down or flat, and the RSI on 15m". The model calls `get_briefing` and its answer matches the briefing's trend and RSI values.
- **AC8** All gates are clean. The architecture test passes (no NumPy in the domain). There are 23 MCP tools.

## Progress

- 2026-12-08: spec written.

## Result

_Not finished._
