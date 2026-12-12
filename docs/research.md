# Strategy research

Phase 2, started 2026-12-11 after all features (F01 to F36) were done. The goal: learn which
simple, explainable rules have a real edge on crypto spot, using the app itself, and carry the
survivors to paper trading. Learning includes writing down what does not work.

## Setup

- App: `docker compose up -d` (pt-app and pt-app-sandbox). Every backtest is a real app run, so the
  overfitting guard counts it as an attempt and every result carries a deflated Sharpe.
- Data: BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT on 1d, 4h and 1h, 2019-01-01 to 2026-12-11 (SOL from
  2020-08). Gaps are Binance outages (2019-03, 2019-05).
- Holdout: 25%, frozen on first use. **In-sample ends 2024-12-15**; 2024-12-15 to now is hidden
  until a candidate is final. Fees 0.1% taker, slippage 2 bps (app defaults, no BNB discount).
- Harness: `python research/lab.py run <strategy.py> <symbols> <tf> '<params json>' --tag Hn`
  runs each symbol on three periods: `full` (2019 to the cutoff), `a` (2019 to 2021, mostly bull)
  and `b` (2022 to the cutoff, bear then recovery). Results are logged to `research/results.jsonl`;
  `python research/lab.py table Hn` prints them. Strategies are in `research/strategies/`.

## Protocol

1. **Write the hypothesis first**, here, with its parameters and its pass rule, before running it.
   Parameters come from common practice, not from looking at results.
2. **Run it on all four coins and both halves** with the same parameters.
3. **Pass rule (in-sample):** on at least 3 of 4 coins in `full`, either a higher Sharpe than buy
   and hold, or a similar Sharpe (within 0.1) with a max drawdown at least 15 points smaller; no
   half (`a` or `b`) where it is clearly broken on most coins; at least 20 round trips in all.
4. **Robustness:** a survivor gets one parameter sweep around its preset. The result must be a
   plateau, not an isolated peak (the sweep page warns about peaks).
5. **Holdout once:** `validate_on_holdout` on the final version only. A pass there makes it a
   candidate; a fail ends it (no tuning on the holdout).
6. **Paper trading:** candidates run live on the paper account with a small reserved budget and
   risk stops, and are compared with buy and hold over the same weeks (F34 compare table).

Long-only spot comes first (no shorting). Futures (shorts, funding) come after.

## Hypotheses

| # | Idea | Rule and preset | Timeframes | Status |
|---|------|-----------------|------------|--------|
| H0 | Baseline | Buy and hold | 1d | done (baseline) |
| H1 | Trend filter (time-series momentum) | Hold while close > SMA(100), else cash | 1d | **failed** in-sample (1 of 4 coins) |
| H2 | Breakout (turtle) | Enter close > prior 20-candle high, exit close < prior 10-candle low | 1d, 4h | 1d: passed in-sample and sweep, **failed holdout rule**; 4h: failed |
| H3 | Dip-buying in an uptrend (RSI-2) | Close > SMA(200) and RSI(2) < 10: buy; exit close > SMA(5) or 20 candles | 1d, 4h | **failed** (loses on most coins) |
| H4 | Breakout both ways (futures 1x) | H2 on USDⓈ-M futures, plus a short on a close below the prior 20-candle low, covered above the prior 10-candle high; funding paid and received | 1d | **failed** (Sharpe 0.55 to 0.82; the shorts lose) |
| H5 | Volatility targeting on H2 | H2 signal; size = min(1, 40% / realised 30-day volatility, annualised); resize only when the size moves by more than 25% | 1d | **passed** in-sample and sweep (v2, after a sizing fix); **paper trading since 2026-12-11** |
| H6 | The AI agent against H5 | A built-in `trade` agent session (qwen3.5:27b on the team Ollama), BTC, ETH and SOL spot, 4h wake-ups, the default limits, a neutral brief (below), against H5 v2 on the same coins over the same weeks | live, 4h | registered 2026-12-11; waits for the person to set the model |

**H6 design (written before it starts, 2026-12-11).** A model cannot be backtested on history it
may have read in training, so this is forward only. Same coins as the H5 paper runs, same start
day, compared in percent (the agent's budget can differ). Brief, the same for the whole test and
not hinting at H5's rules: "Trade BTCUSDT, ETHUSDT and SOLUSDT on spot (long or cash). Goal: a
better risk-adjusted return than holding these coins over the coming weeks. You wake every 4
hours; trading is optional on each wake. Fees are 0.1% per trade, so avoid overtrading. Keep a
stop for every position." Judged on or after 2027-02-05 with the F34 report and compare table:
the agent wins if its return and Sharpe beat both H5 (the three runs combined) and holding.
Also reported: decisions, hit rate, trades, fees, model calls and latency. Calls are capped at
40 a day to share the GPU fairly.

**H4 and H5 pass rule (written before running, 2026-12-11, with the holdout already known to be a
bear market):** the in-sample rule of the protocol, plus a Sharpe above 0 in both halves on at
least 3 of 4 coins. Neither goes to the holdout again: a pass goes straight to forward paper
trading, which is the real test. "Profitable" means: after at least 8 weeks of paper trading,
a positive return and Sharpe, and a better Sharpe than buy and hold over the same weeks.

Ideas for later: volatility targeting (size = target vol / realised vol), time-series momentum on
30 and 90-day returns, weekend and hour-of-day seasonality, grid and DCA bots against buy and hold,
funding arbitrage, and the agent modes (an LLM trading from the briefing) against these baselines.

**H2 holdout rule (written before the look, 2026-12-11):** preset 20/10 on 1d, `donchian` v1.
Pass if on at least 3 of 4 coins the holdout Sharpe is within 0.1 of buy and hold or better, or
the max drawdown is at least 15 points smaller; and the four-coin average Sharpe is above zero.

## Journal

Newest first. Each entry: what ran, the numbers that matter, what it taught.

### 2026-12-11: third session (H5 corrected, H4, the futures hang found)

**Correction: the first H5 results were wrong.** `fit()` used `Decimal.quantize(step)`, which
rounds to the step's number of decimals (8), not to a multiple of the step. Every quantity sell
was rejected with LOT_SIZE (44 to 321 per run), so the first H5 table and sweep did not test H5.
The three live runs (L-12e8a1d6, L-82efcd79, L-a9420d84) were stopped with no fills. All earlier
H0 to H3 runs were checked: none had a rejected order. The harness now records rejected orders
and prints `REJECTED n` beside a result; a result with rejections does not count.

**H5 v2 (fixed): passes again.** Sharpe / drawdown: BTC 1.49 / -41%, ETH 1.14 / -37%, SOL 1.32 /
-46%, BNB 1.18 / -38% (fails: Sharpe 0.14 below holding). Every half above 0. Sweep (S-e00a4eac,
S-23358688, S-17e1dcd1, S-66c7e12f; 80 runs, none rejected): a plateau again, Sharpe 1.05 to
1.58, with a lower target giving a lower drawdown (BNB at 0.2: 1.15 to 1.22 / -21%).

**Paper trading restarted with `donchian_vt@2`**, same settings: L-106c9279 (BTC), L-2bccbeaa
(ETH), L-c84c25c2 (SOL), 3,000 USDT each, 40% loss stop. Judged on or after 2027-02-05.

**H4 long and short on futures (1x): failed.** Sharpe / drawdown: BTC 0.76 / -57%, ETH 0.55 /
-78%, SOL 0.81 / -77%, BNB 0.82 / -69%, against 1.1 to 1.3 for holding. Even in the 2022-2024
half, which held the 2022 crash, it lost on ETH (-47%) and BNB (-6%). Breakout shorts in crypto
are squeezed by sharp rallies, and paying funding while short in a rising market adds to it.
(1 to 3 orders per run were rejected for balance when sizing at 95% after a loss; too few to
change the verdict.) Lesson: on these coins, staying in cash beats being short.

**R-F4 found and fixed (commit 3b94d8a).** Futures backtests did not hang; they were very slow.
Funding points are stored on a 1 h bucket but come every 8 h, so the stored coverage was a run
of single points and every 8 h gap looked like a hole. Each run fetched each gap again from
Binance (thousands of requests), and the result never filled the gap. Coverage is now one span
from the first to the last point. A futures backtest takes seconds again. The extra safety from
the earlier fix stays: a run can no longer stay in `running` after an error or a cancel.

**R-F5 (not a bug, worth knowing):** futures backtests use the spot candles and the spot symbol
filters (BTC step 0.00001), so `ctx.symbol` agrees with what the engine accepts.

### 2026-12-11: second session (H4, H5, first paper trading)

**H5 volatility-targeted breakout: passed in-sample.** Sharpe / drawdown (hold in brackets):
BTC 1.50 / -45% (1.17 / -76%), ETH 1.13 / -38% (1.09 / -79%), SOL 1.27 / -52% (1.19 / -96%),
BNB 1.09 / -38% (1.32 / -75%; fails, Sharpe 0.23 lower). 3 of 4 coins, Sharpe above 0 in every
half. Against H2: better on BTC, about the same on ETH, lower on SOL and BNB; drawdowns lower on
all four.

**H5 sweep** (target 0.2 to 0.8 by vol window 14 to 90; S-41780406, S-6b41ff1d, S-e6e64859,
S-2e00cbd0): the smoothest plateau so far. Sharpe moves by about 0.2 over the whole grid on every
coin; a lower target mostly buys a lower drawdown (BTC at 0.2: 1.56 / -31%). The preset 0.4 / 30
sits mid-grid and was kept.

**Forward paper trading started 2026-12-11** on the live Binance feed, `donchian_vt` v1 preset,
1d, 3,000 USDT each, 40% loss stop: L-12e8a1d6 (BTC), L-82efcd79 (ETH), L-a9420d84 (SOL). BNB
left out because it failed in-sample. Judged after at least 8 weeks (on or after 2027-02-05) against buy
and hold over the same weeks (F34 compare). It only enters on a fresh breakout, so it may sit in
cash for a while. The app has to be running (`docker compose up -d`) for the runs to trade; time
the app is off is skipped, not caught up.

**H4 (long and short on futures): blocked.** Futures backtests hang in `running` with idle CPU
(R-F4, below). The hung code is kept in `research/repro/`.

**App findings:**
- R-F4 (fixed later the same day, see above): a futures backtest can stay in `running` forever: r-84e398e4, r-e2d207b1 (a strategy
  exception: the same exception in spot fails cleanly with `strategy_exception`), and r-2ddd744c
  (no exception; all 2,175 bars processed, start before the perpetual listed). Being fixed.
- Strategy-writing lesson: `Decimal(repr(x))` breaks on NumPy floats (`np.float64(...)` in
  NumPy 2); use `repr(float(x))`. Float quantities also fail LOT_SIZE; quantize to `ctx.symbol.step`.

### 2026-12-11: first session (H0 to H3)

**Check of the engine.** The SMA(100) filter on ETH and BTC was recomputed by hand in pandas
(next-open fills, 0.12% per side): Sharpe 0.92 and 1.40, drawdown -75% and -39%, against the
app's 0.92 and 1.40, -74% and -37%. The backtester can be trusted.

**Baseline (H0), in-sample 2019 to 2024-12-15, 1d** (Sharpe / max drawdown): BTC 1.17 / -76%,
ETH 1.09 / -79%, SOL (from 2021-03) 1.19 / -96%, BNB 1.32 / -75%. In the 2022-2024 half:
0.74, 0.32, 0.50, 0.46. Holding crypto paid, with drawdowns of three quarters.

**H1 SMA(100) filter: failed.** Better than holding only on BTC (1.40 / -37%). ETH 0.92 / -74%,
SOL 0.99 / -84%, BNB 1.27 / -77%: whipsaws in the 2021-2022 top gave back the protection.

**H3 RSI-2 dip buying: failed hard.** 1d Sharpe 0.33 to 0.42; 4h negative on 3 of 4 coins (BTC
4h -50% over 288 trades, profit factor 0.74). Lesson: short-term mean reversion that works on
stock indexes does not survive 0.1% fees on crypto, and crypto dips keep going more often.

**H2 Donchian 20/10 on 1d: passed in-sample.** Sharpe / drawdown: BTC 1.31 / -52%, ETH 1.15 /
-46%, SOL 1.39 / -71%, BNB 1.31 / -38%; 107 round trips. It gives up part of the bull return
(BTC +1,615% against +2,571%) to cut a third of the drawdown. On 4h it failed (ETH 0.89, SOL
0.94): more trades, more fees, more noise.

**H2 sweep** (entry 10 to 55 by exit 5 to 20, 30 cells per coin, sweeps S-332ac78e, S-99534948,
S-a56dc00f, S-a07286d3): a broad plateau, Sharpe 1.0 to 1.5 in most cells on every coin, no
isolated peak. The preset stayed 20/10; it was not moved to the best cell.

**H2 holdout (2024-12-15 to 2026-12-11; SOL from 2025-05-11): failed the rule.** The hidden
period was a bear market: buy and hold lost 37% (BNB) to 66% (SOL), Sharpe -0.24 to -0.68.

| Coin | Donchian return | Hold return | Donchian Sharpe | Hold Sharpe | Donchian DD | Hold DD |
|------|----------------:|------------:|----------------:|------------:|------------:|--------:|
| BTC | -17.9% | -55.1% | -0.33 | -0.66 | -37% | -63% |
| ETH | -37.6% | -63.4% | -0.57 | -0.42 | -55% | -70% |
| SOL | -17.3% | -66.5% | -0.20 | -0.68 | -33% | -74% |
| BNB | +29.1% | -38.7% | +0.57 | -0.24 | -31% | -66% |

Relative to holding it did its job on every coin (it lost a third to a half as much), and 3 of 4
coins met the per-coin rule (ETH missed by 0.05 Sharpe and 0.5 drawdown points). But the
four-coin average Sharpe was -0.13, below the zero the rule asked for. By the protocol, H2 is not
a candidate and is not tuned further on this data.

**What this taught:**
- A long-only trend rule on spot is a drawdown reducer, not a money maker in a bear market.
  It cannot earn when every coin falls 40 to 65% over two years; it can only lose less.
- In-sample results from 2019 to 2024 were flattered by two huge bull runs.
- Of three textbook rules, only breakout held up; dip buying and the plain SMA filter failed.

**Caution for what comes next:** I now know the holdout was a bear market. Any new idea chosen
because of that (shorting, for example) has a weaker holdout test, and the holdout has been
looked at twice per dataset. From here on, forward paper trading is the honest test.

**App findings** (to fix later, small):
- R-F1: a market buy sized by `percent=` reserves the price plus a 5% buffer
  (`_STOP_BUFFER` in `domain/exchange/account.py`), so `percent` above about 95 is rejected with
  `insufficient_balance`. Binance fills it. The guide should say so, or a percent market buy
  should go out as `quote_order_qty`.
- R-F2: the REST sweep (`POST /api/sweeps`) has no `metric` field, so it always ranks by total
  return; the service supports other metrics.
- R-F3: the holdout look count is per dataset, not per strategy: the first strategy checked on a
  dataset after the buy-and-hold baseline already shows 2 looks.

**Next:** (1) H4: long and short Donchian on USDⓈ-M futures at 1x, in-sample only, judged with
the caution above, then forward paper trading. (2) H5: volatility targeting on top of H2.
(3) Put H2 1d on paper trading anyway as a forward test of the "lose less" claim, with a small
budget, against buy and hold (F34 compare).
