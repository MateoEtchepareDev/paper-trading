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
| H7 | Funding carry (market neutral) | `bot.funding_arb` app defaults: long spot, short USDⓈ-M perpetual of the same size, leverage 2, buffer 10%, entry and exit spread -0.1% | 8 h funding | **failed** (liquidations; carry now 1 to 2.5% a year on capital) |
| H8 | Trend ensemble on 4h | average of 13 SMA crosses (fast 10/20/50/100 < slow 50/100/200/400 candles) times min(1, 50% / 30-day vol); no tuning | 4h | **passed** walk-forward 2021 to 2026, bear +17% (hold -52%) |
| H9 | The AI supervisor | built-in `supervise` agent (qwen3.5:27b) choosing between `donchian_vt@2` and `ens_sma_vt@1` on BTC, ETH, SOL, 4h wakes, min run 24 h (the app maximum; 72 was refused before start), 200 USDT | live, 4h | **not started**: the app's guard refuses both strategies for a supervisor (guard warnings; holdout not cleanly checkable) |
| H6 | The AI agent against H5 | A built-in `trade` agent session (qwen3.5:27b on the team Ollama), BTC, ETH and SOL spot, 4h wake-ups, the default limits, a neutral brief (below), against H5 v2 on the same coins over the same weeks | live, 4h | **running since 2026-12-12**: A-e7dd87ae, 200 USDT |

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

**H7 design and pass rule (written before running, 2026-12-12).** Why: H2 to H5 can only lose
less than holding in a bear market; a hedged carry earns from funding, not from the price, so it
is the one idea here that can make money when every coin falls. Run the bot backtest on BTC,
ETH, SOL and BNB over `full`, `a` and `b`, 10,000 USDT, app defaults (no tuning). Pass on at least
3 of 4 coins in `full`: annual return above 5% (better than parking USDT), Sharpe above 1, max
drawdown under 10%, no liquidation; and a positive return in both halves. Caveat written now:
funding was high in the 2021 and 2024 bull runs and is usually low in bear markets, so a pass
says "carry existed in 2019 to 2024", and only forward paper trading says whether it exists now.

**Walk-forward protocol (written before running, 2026-12-12; the user asked to keep testing and
tune until a rule makes money).** Tuning on all of history makes anything look profitable, so
tuning is done only inside a walk-forward: every 6 months, the grid cell with the best Sharpe on
the previous 24 months is traded on the next 6, which it has not seen. Only those unseen months
(2021-01 to 2026-12, bear included) are scored; harness `research/wf.py` (local copies of the
app's candles, 0.12% per unit of turnover), log `research/wf.jsonl`. Pass rule, on the
equal-weight four-coin sleeve portfolio: out-of-sample Sharpe above holding's and above 0.5,
total return above 0, **and a positive return in 2025-01 to 2026-12** (it must make money in the
bear, not just lose less). Every strategy tried is counted; with N tried, the best Sharpe from
pure luck is about sqrt(2 ln N / years), so the winner must clear that too. Survivors are
confirmed in the app (lab.py) and go to paper trading.

**Forward paper plan (2026-12-12, user: "trade 24/7 and learn").** All in the app, unattended:
H5 (running), H8 (4 coins, 150 USDT each), H6 (trade agent, 200 USDT) and H9 (supervisor agent,
200 USDT, brief in `research/start_live.py`). Started by `python research/start_live.py`, which
skips what already runs. **H9 pass rule:** same as H6: on or after 2027-02-05, its return and
Sharpe beat both holding and H8 over the same weeks. All judged in percent. Blocked until the
person raises the live-run limit (3 now; 10 needed) and sets the model connection.

**Scalping study (written before running, 2026-12-14, 02:25 ART; user: "learn scalping until
12:30 Argentina time, test and react to real time data").** Scalping = holding seconds to
minutes. Costs at Binance VIP0 (no BNB): spot 0.1% maker and taker, so 20 bps a round trip;
USDⓈ-M futures 0.02% maker, 0.05% taker, so 10 bps taker in and out, 7 bps maker in and taker
out, 4 bps maker both ways. The BTC spread is one tick (under 0.01 bps), so fees are the cost.
Coins BTC, ETH, SOL. Data: (1) Binance aggTrades history (data.binance.vision), futures and
spot; **development days 2026-11-24 to 2026-12-07**, **unseen days 2026-12-08 to 2026-12-12** (12-13 was not yet published)
(not looked at until a rule is final); (2) a live recording of the top-5 book every 100 ms and
every trade, spot and futures, from 2026-12-14 02:22 to 12:30 ART (`research/scalp/record.py`),
which is the forward test. Fills: taker at the trade price that follows the signal (next print,
so no same-trade look-ahead); maker only when a later trade prints strictly through the price.

| # | Idea | Rule and preset | Data |
|---|------|-----------------|------|
| S1 | Cost reality | share of 10 s, 30 s, 1 m, 5 m and 15 m moves larger than 4, 10 and 20 bps | history |
| S2 | Trade-flow momentum | signed taker volume over 30 s, z-score above 2 against the past hour: follow it, exit after 60 s (taker) | history, live |
| S3 | Shock reversal | 1 m return beyond 3 standard deviations of the past hour's 1 m returns: fade it, exit after 5 m (taker) | history, live |
| S4 | Book imbalance | top-5 imbalance (bid - ask) / (bid + ask) above 0.6: follow it, exit after 10 s | live only |
| S5 | Passive market making | quote at the best bid and ask; measure the mid move after each maker fill (adverse selection) against the 4 bps maker round trip | live only |

| S6 | Shock momentum (added 03:00 after S3's development result showed shocks continue: snooped, so it is judged only on the unseen days and live) | 1 m return beyond 4 sigma: follow it, exit after 5 m; taker in and out (10 bps), and taker in with a maker exit (7 bps) | history (unseen only), live |
| S8 | 5-minute overreaction fade (added 02:40 after the edge frontier on the development days showed large reversals after the 1% most extreme 5 m moves: snooped, judged on unseen and live) | 5 m return beyond k standard deviations of the past 6 h of 5 m returns: fade it, exit after `hold`; k 3 or 4, hold 300 or 900 s; taker both ways (10 bps) | history, live |
| S9 | BTC leads alts (registered 02:45, before running) | BTC 10 s return beyond 3 sigma of the past hour's 10 s returns while the alt moved less than half as much (in its own sigmas): trade the alt in BTC's direction, exit after 30 or 60 s, taker (10 bps); also k = 4 | history, live |
| S10 | Skewed market making (registered 04:25, before running) | S5 with a queue model (our order joins the back of the level; only trades at our price, or the level vanishing, move us up); quote the bid only while the top-5 imbalance is above -0.2 and the ask only while it is below 0.2; same exits as S5 | live only |

**Pass rule (scalping):** with the stated fees, on the development days the net mean per trade
is above 0 with a t-statistic above 2 on the three coins together and positive on at least 2 of
3 coins; at most 12 grid cells per idea, all counted. Then, unchanged, a net mean above 0 on
the unseen days **and** on the live recording. Anything else is a fail, written down. The live
paper scalper trades only the best rule (pass or not, labelled) so its fills can be compared
with the replay.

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

### 2026-12-14: scalping (study above; live run until 12:30 ART, final numbers at the end)

**History, futures aggTrades, development days 2026-11-24 to 12-07** (`research/scalp/hist_lab.py`,
`results.jsonl`). Per trade, bps; taker round trip 10.

- **S1 cost reality.** Median absolute move: 10 s about 2 bps, 60 s about 5, 5 m about 11,
  15 m about 18. Only 5 to 6% of 10 s moves exceed 10 bps. A micro trade starts 10 bps behind
  and the price rarely travels that far in seconds.
- **S2 flow momentum: fail.** All 12 cells have a small positive gross edge (+0.06 to +0.95
  bps over 2,854 to 13,589 trades): taker flow does predict the next minute, but by a tenth of
  the fee. Net about -9.5.
- **S3 shock fade: fail**, and the wrong way round: after a 3 or 4 sigma minute the price kept
  going (fade gross -1.2 to -7.5).
- **S6 shock follow (snooped from S3): fail** on the unseen days 12-08 to 12-12: gross -6.6,
  shocks reverted there. A pattern found by looking reversed in the next week.
- **Edge frontier** (`frontier.py`): even the most extreme 0.1% of flow or 10 s returns move
  the price only 1 to 3 bps afterwards. The extreme 5 m moves looked like big reversals (-50 to
  -150 bps), but **S8**, the causal non-overlapping rule built on that, has gross -1.8 to +1.0:
  the tail averages came from a few events counted once per second.
- **S9 BTC leads alts: fail.** Gross +0.3 to +0.9: at one-second reaction the alts have
  already caught up.

**Live** (`scalper.py`, `live_mm.py`; book every 100 ms and every trade, BTC, ETH, SOL futures).
- Every taker lane loses its fees; the hit rate is near 0% because the gross per trade is near
  0 while the fee is 10 bps.
- **S5 market making with a queue model:** gross -1.9 to -2.4 bps per round trip (BTC, ETH,
  SOL), so negative even with a maker rebate (-1.0 to -1.8 net). Fills come mostly just before
  the price moves through us (adverse selection); the spread is 0.02 bps for BTC. An exit that
  never sells below entry (S5b) does not fix it (-0.7 to -2.8 gross). **S10 skew: fail**, no
  better than plain.
- **Latency:** this PC's clock runs about 650 ms ahead of Binance's; the REST round trip to
  the futures servers is about 450 ms. After the clock correction, the websocket data arrives
  about 220 ms after the event (p90 about 750 ms, p99 about 2.6 s). Replays act on exchange
  timestamps as if there were no delay, so real results would be worse than shown.
- **Feed fix:** twice (02:42, 02:45) every websocket stalled for about 60 s while REST
  answered. `feed.py` now keeps two connections per stream (first message wins), reconnects a
  quiet connection within 5 s, polls the book over REST during a stall and fills trade-id gaps
  over REST. Tested with a forced 15 s outage: the book kept coming, 0 trade-id gaps.

**Live totals when the runs stopped (05:45 ART; Claude Code stopped them because the PC was
low on memory, Docker's VM held about 6 GB).** Simulator, 1.4 h after the feed fix, 20,826
paper trades of 100 USDT: every lane negative. Gross per trade (bps) / net: `mm_opt` (17,072
trades) +0.15 / -3.86; `mm_cons` (2,185) -1.90 / -6.23; `imb_taker` (914) +0.44 / -9.56;
`imbmm_cons` (486) -1.17 / -5.34; `imb_bracket` (75) -0.63 / -9.67; `flow_taker` (48)
-0.40 / -10.40; `flow_bracket` (45) +2.88 / -5.65, the only one positive at VIP9 fees (+0.31,
45 trades, t -2.7 at VIP0: noise). The pre-registered rule (net mean above 0) fails everywhere.
**App lane** (S4 sent as real paper futures orders through the app, 60 USDT, 3x): 40 complete
round trips, gross +0.83 bps, fill against the touch at the decision +0.52 bps worse on entry
and 0.68 better on exit (the app fills on its own feed a few hundred ms later), net -9.17 after
fees; the futures wallet went from 100 to 97.74 USDT. One close was refused with HTTP 400 (not
yet explained; no position was left open). The app's fills agree with the simulator's within
about 1 bp, so the simulator's conclusions hold for trading through the app.

**App findings (scalping session):**
- **R-F5, fixed:** live futures paper orders were matched on the Binance **spot** book and
  charged spot fees (0.1%). A 0.002 BTC market buy filled at the spot ask 47,326.21 while the
  futures ask was 47,307.60 (3.9 bps worse), then paid 0.1%. Cause: `main.py` gave
  `FuturesLive` the spot stream factory and no fee schedule. Now it gets `usdm_stream`
  (ccxt `binanceusdm`) and `USDM_FEES` (0.02% maker, 0.05% taker). Checked after the rebuild: a
  buy filled at the recorded futures ask 47,150.10 and the sell at the bid 47,154.20. Tests:
  `test_rf5_futures_parity.py`, `-m network test_rf5_usdm_stream_network.py`; 623 futures tests
  pass. Futures **backtests** still charge the spot schedule (`market.fees()`), so H4's futures
  results were costed at 0.1% a side, on the cautious side.
- **R-F6, open:** the futures journal stores fills without their fee, so a restart replays
  every past fill with the current schedule (the two test fills before the fix were re-costed at
  0.05%). Only those two test fills were affected. Fix: put the commission in the fill command.
- **R-F7, small:** a futures market order can return `NEW` and fill on the next book about
  100 ms later; Binance answers a market order already filled.

**What scalping taught:**
- At retail fees (VIP0) the cost of one round trip (4 to 10 bps) is larger than everything
  the simple signals predict (about 1 bp). The fee, not the signal, decides the result.
- Market making is not free spread: a slow quoter is filled by the people who know more, and
  loses more than the spread even when the exchange pays a rebate.
- Speed is the edge in this game: the BTC lead over alts and the book imbalance are real but
  gone within a second; we see the market about 0.2 to 0.8 s late from here.
- Scalping as a retail strategy on these coins is a way to pay fees. The research's trend
  rules (H5, H8), which trade a few times a month, remain the only candidates.

### 2026-12-12: weekly check 1 (forward tests, day 0 to 1)

All forward tests are flat in cash, as a trend rule should be in a downtrend: H8 (4 runs, 2
candles each, 0 fills), H5 (3 runs, 0 daily candles processed: the app was down at the
2026-12-12 00:00 UTC close, which was skipped), H6 (A-e7dd87ae, 2 decisions, both hold: "all
three below their 4h EMA200, bearish trend", confidence 0.75). H9 still refused by the guard.
Nothing to judge; first judgement on or after 2027-02-05.

### 2026-12-12: fifth session (walk-forward search, H8 trend ensemble on 4h)

**Method.** `research/wf.py`, walk-forward as registered above. Unseen months 2021-01 to
2026-12; "bear" is 2025-01 to 2026-12, where holding the four coins lost about 52%. Portfolio =
the four coins equal-weight. An online survey (Haiku agent) found real out-of-sample evidence
only for trend and momentum in crypto; funding as a predictor, pairs and seasonality had none.

| Strategy | tf | Unseen return | Sharpe | Max DD | Bear return | Bear Sharpe |
|---|---|---:|---:|---:|---:|---:|
| hold | 4h | +343% | 0.71 | | -52% | |
| tsmom (tuned L) | 1d | +744% | 1.08 | -59% | +2% | 0.18 |
| sma cross (tuned) | 1d | +561% | 0.98 | -58% | -4% | 0.06 |
| donchian (tuned) | 1d | +544% | 1.04 | -55% | -3% | 0.04 |
| sma cross (tuned) | 4h | +930% | 1.20 | -56% | +19% | 0.46 |
| sma cross + vol target (tuned) | 4h | +456% | 1.29 | -36% | +18% | 0.50 |
| **ensemble of 13 SMA crosses, no tuning** | **4h** | **+1,076%** | **1.29** | **-50%** | **+14%** | **0.40** |
| **same + vol target 0.5, no tuning** | **4h** | **+349%** | **1.12** | **-38%** | **+17%** | **0.48** |
| RSI / Bollinger reversion (tuned) | 1d | -23% / -28% | ~0 | | -15% / -35% | |
| weekday (tuned) / hour of day (tuned) | 1d / 1h | -67% / -96% | | | | |
| weekend 10-day-high rule (Quantpedia) | 1h | +10% | 0.33 | -9% | -6% | -0.82 |

**Timeframe check of the ensemble (no tuning):** bear return 1h -30%, 2h -5%, **4h +14%, 6h
+10%, 8h +10%**, 12h -10%, 1d -25% (with vol target: 2h +2%, 4h +17%, 6h +11%, 8h +10%, 12h -7%,
1d -19%). A hump centred on 4 to 8 h candles, not a single lucky cell. **Double fees** (0.24% a
side): ensemble 4h bear +8.5%, with vol target +11.6%; still positive.

**Luck check:** about 35 strategies and variants tried so far; the best unseen Sharpe from luck
alone over 6 years is about sqrt(2 ln 35 / 6) = 1.09. The plain 4h ensemble (1.29) clears it,
the vol-targeted one (1.12) barely does. Both beat holding (0.71).

**Verdict: H8 = ensemble SMA trend on 4h with vol target 0.5 passes the walk-forward rule**
(Sharpe above hold and 0.5, positive overall, positive in the bear). It is the first rule that
made money in the bear on unseen data. Caveats: the bear gain is modest (+17% over two years,
Sharpe 0.48), the drawdown is still -38%, and today it is almost all in cash (BTC 5%).

**App check (Haiku agent, `research/strategies/ens_sma_vt.py`, saved as `ens_sma_vt@1`, tag H8,
no rejected orders).** 2022-2024, app against harness: BTC Sharpe 0.95 / 0.99, return +97% /
+104%; ETH 0.41 / 0.48; SOL 1.11 / 1.09; BNB 0.73 / 0.70. The app rebalances only on a 10-point
move, which explains the small gap; the harness can be trusted. In-sample `full` Sharpe 1.37 to
1.56 on all four coins against holding's 1.09 to 1.32.

**Paper trading: started 2026-12-12** (after the user raised the live limit to 10 and set the
model): L-fd698dcd (BTC), L-14a98721 (ETH), L-5fc81a0e (SOL), L-03f3bfa1 (BNB). Planned before: `ens_sma_vt@1`, 4h, tv 0.5, BTC, ETH, SOL and BNB, 250 USDT each, started at 150 each (the free paper balance), 40% loss stop, judged with H5 on or after 2027-02-05 against holding.

### 2026-12-12: fourth session (H7 funding carry)

**The app had been down** (containers stopped, restart policy `unless-stopped`), so the three H5
paper runs had not traded; restarted 04:53 UTC and they resumed. Time off is skipped, not caught
up. Paper trading only means something if Docker Desktop runs all day.

**H7 funding carry (`bot.funding_arb` defaults): failed.** Harness `research/carry.py`, log
`research/carry.jsonl`. At leverage 2 the short leg was liquidated on BTC (2024-03, at 69,858)
and SOL; at leverage 1 (H7b, registered before its run) BTC was still liquidated when it doubled
from 2022 to late 2024: the bot never moves margin from the spot leg to the short, so a hedged
position can still blow up. Runs starting in 2019 or on BNB did not open (`no_trade`, 0 periods);
not debugged, because the decisive question was answered another way. Where it ran, 2022 to
2024: ETH +14.3% (about 4.6% a year), SOL +10.2%, BTC +20.6% before its liquidation.

**Carry now, from Binance's public funding history** (sum of 8 h rates; the return on capital
is about half, since half sits in spot, before about 0.4% fees a round trip):

| Coin | 2022 | 2023 | 2024 | 2025 | 2026 | last 90 days, a year |
|------|-----:|-----:|-----:|-----:|-----:|-----:|
| BTC | 4.2% | 7.9% | 12.0% | 5.1% | 3.2% | 5.0% |
| ETH | 0.8% | 8.3% | 13.0% | 4.9% | 2.1% | 3.7% |
| SOL | -38.0% | 1.3% | 13.7% | 0.4% | -0.2% | 3.6% |
| BNB | -12.6% | -8.3% | -3.3% | -2.1% | 2.6% | 2.7% |

So carry paid about 6 to 7% on capital in the 2024 bull run, and about 1 to 2.5% now, below what
parked USDT earns. Not a candidate. **Lesson:** funding is a bull-market premium; it shrinks
exactly when the price strategies also stop working, so it does not diversify them much.

**Where things stand.** No rule found so far makes money in the current bear regime; the best
(H5) loses less than holding. "Profitable" can only be shown by the forward paper runs (H5 since
2026-12-11, judged on or after 2027-02-05). New in-sample hypotheses add attempts without
adding evidence about now. **Next:** keep the app running; check the H5 runs weekly against
buy and hold; H6 once the person sets the model; possible repair of the funding bot (margin
top-up from the spot leg) only if funding returns above about 10% a year.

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
