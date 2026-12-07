# F07 Metrics

Status: **done** (2026-12-07). Requirements: R5. Depends on F03 (models). Significance metrics are F12, live metrics F16.

## Goal

Turn a run's equity curve, fills and candles into the metric set in [design.md §9](../design.md#9-metrics): returns, risk, trade statistics, exposure, concentration and benchmark, for all trades and split into longs and shorts. Pure domain code.

## Decisions

- Metrics use `float` (statistics, not money). Inputs that are `Decimal` are converted once at the start.
- **Round trips** (the "trades" in trade statistics) are built from fills: a round trip starts when the position leaves 0 and ends when it returns to 0. Adding to or reducing a position inside it is part of the same round trip. Entry and exit prices are volume-weighted averages. Spot is long only, but the code supports shorts (negative positions) for futures later.
- **Annualisation** is given by the caller: `periods_per_year` (for example 365 × 24 for 1-hour crypto candles, 252 for daily stocks) and `days_per_year` (365 or 252).
- **Risk-free rate** defaults to 0, and can be set as an annual rate.
- A metric that cannot be computed (no trades, zero volatility, no drawdown) is `None`, never NaN or infinity. The JSON shows `null`.

## Files

```
backend/src/papertrading/domain/metrics/__init__.py
backend/src/papertrading/domain/metrics/round_trips.py
backend/src/papertrading/domain/metrics/returns.py
backend/src/papertrading/domain/metrics/risk.py
backend/src/papertrading/domain/metrics/trades.py
backend/src/papertrading/domain/metrics/report.py       # compute_metrics: everything together
backend/tests/domain/metrics/__init__.py
backend/tests/domain/metrics/test_round_trips.py
backend/tests/domain/metrics/test_returns.py
backend/tests/domain/metrics/test_risk.py
backend/tests/domain/metrics/test_trades.py
backend/tests/domain/metrics/test_report.py
```

## Interfaces

```python
@dataclass(frozen=True) class RoundTrip:
    direction: Literal["long", "short"]; entry_time: int; exit_time: int
    entry_price: float; exit_price: float; max_qty: float
    pnl: float            # in quote, after all fees of its fills (fees in base or BNB valued at the fill price; BNB at the given bnb price or ignored)
    return_pct: float     # pnl / entry cost * 100
    fees: float; bars: int  # candles from entry to exit, counted with the candle times given

def build_round_trips(fills: Sequence[Fill], candle_times: Sequence[int]) -> tuple[list[RoundTrip], RoundTrip | None]
# second value: the round trip still open at the end, valued at the last fill (reported separately, not in statistics)

@dataclass(frozen=True) class MetricsInput:
    equity: Sequence[tuple[int, float]]      # (time ms, equity), one per candle close
    candles: Sequence[Candle]                # same times, for buy and hold and exposure
    fills: Sequence[Fill]
    initial_equity: float
    periods_per_year: float; days_per_year: float = 365.0
    risk_free_annual: float = 0.0
    outlier_sigma: float = 3.0

def compute_metrics(inp: MetricsInput) -> Metrics
```

`Metrics` is a frozen dataclass with `to_dict()` (keys are snake_case codes; values are numbers or `None`). Groups and fields:

| Group | Fields |
|-------|--------|
| returns | `total_return_pct`, `final_equity`, `annual_return_pct` (CAGR from the first to the last candle time), `buy_and_hold_return_pct`, `gross_profit`, `gross_loss`, `net_profit`, `fees_paid`, `max_run_up_pct`, `monthly_returns` (list of `{year, month, return_pct}`), `yearly_returns` (list of `{year, return_pct}`) |
| risk | `annual_volatility_pct`, `max_drawdown_pct` (negative number), `max_drawdown_duration_bars`, `max_drawdown_duration_days`, `sharpe`, `sortino`, `calmar` |
| trades (all, long, short) | `trades`, `win_rate_pct`, `avg_win`, `avg_loss`, `win_loss_ratio`, `profit_factor`, `expectancy`, `largest_win`, `largest_loss`, `largest_win_pct_of_gross_profit`, `largest_loss_pct_of_gross_loss`, `avg_bars_in_wins`, `avg_bars_in_losses`, `worst_losing_streak` |
| exposure | `time_in_market_pct`, `max_position_qty`, `max_position_value` |
| concentration | `outlier_trades`, `outlier_pnl`, `outlier_share_of_net_pct`, `net_without_outliers` |
| benchmark | `alpha_annual_pct`, `beta`, `correlation` (of period returns against buy and hold) |
| other | `open_round_trip` (or `None`), `bars`, `start_time`, `end_time` |

Formulas (period return r_t = equity_t / equity_{t-1} − 1, mean m, standard deviation s with ddof = 0, risk-free per period rf = (1 + risk_free_annual)^(1/periods_per_year) − 1):

- Sharpe = (m − rf) / s × √periods_per_year
- Sortino = (m − rf) / d × √periods_per_year, where d = √(mean(min(r_t − rf, 0)²))
- Calmar = annual_return_pct / |max_drawdown_pct|
- Annual volatility = s × √periods_per_year × 100
- CAGR = (final / initial)^(days_per_year / days) − 1, with days = (end − start) / 86,400,000 ms
- Max run-up = largest rise from a running low to a later high, in %
- Drawdown duration = longest stretch of candles with equity below its running peak
- Profit factor = gross profit / |gross loss| (both from round trips)
- Expectancy = mean round-trip P&L
- Outlier = a round trip whose P&L is more than `outlier_sigma` standard deviations from the mean (needs at least 5 round trips, otherwise 0 outliers)
- Beta = cov(r, b) / var(b), alpha annual = (m − beta × mean(b)) × periods_per_year × 100, where b is the buy-and-hold period return
- Monthly and yearly returns: compounded period returns within each calendar month and year (UTC)
- Time in market = % of candles with a non-zero position at the close

## Tasks

1. One builder: everything above.

## Acceptance criteria

- **AC1** Round trips: scaling in and out, a full exit, and a position still open at the end, all with hand-worked entry and exit prices, P&L and fees (fees in base, in quote and in BNB).
- **AC2** Every formula above has a test on a small series with the value worked by hand (or with an independent NumPy calculation inside the test), to 1e-9.
- **AC3** Edge cases give `None`, not errors or NaN: no trades, a flat equity curve, a single candle, all winning trades (no losses), no drawdown.
- **AC4** The long/short split: a series with both long and short round trips reports each group separately, and "all" matches their combination.
- **AC5** Monthly and yearly returns compound correctly across a month boundary and a year boundary.
- **AC6** `to_dict()` is JSON serialisable (`json.dumps` with `allow_nan=False` passes) for every test case.
- **AC7** All gates are clean, and pyright strict passes on `domain/`. NumPy may be used in the tests only, not in the domain code. The domain uses `math` and `statistics`.

## Test plan

Unit tests with small hand-made equity curves, candles and fills. NumPy cross-checks in the tests (add `numpy` to the dev group).

## Progress

- 2026-12-07: spec written. Built (54 tests). Tester: all formulas match NumPy to 1e-9 (19 tests added).
- 2026-12-07: lead fix: a BUY with the commission in the base asset now adds only the net quantity to the position (as on Binance spot), so selling what you hold closes the round trip. Added `Assets(base, quote)` and `base_asset`/`quote_asset` on `MetricsInput` instead of guessing from the symbol name. A Haiku agent updated the 6 tests that used the old gross-quantity model and added 2 tests for explicit assets. Done.

## Result

**Finished:** 2026-12-07.

**How to test it:**

```
uv run pytest backend/tests/domain/metrics
uv run pyright backend/src/papertrading/domain/metrics
```

**How it was tested:**

- 50 builder tests, hand-worked and NumPy cross-checks, for every formula and every acceptance criterion.
- 21 tester tests on a realistic case: 1,000 seeded hourly candles crossing Feb 1, 10 round trips with fees in quote and in base. Total return, CAGR, volatility, Sharpe and Sortino (also with a 5% risk-free rate), drawdown and its duration, run-up, Calmar, beta, alpha, correlation, the trade statistics, exposure, and the monthly and yearly returns all match independent NumPy values to 1e-9.
- Probes: a fill that crosses zero splits into a long and a short round trip; every edge case gives `null`; JSON with `allow_nan=False` works.
- The tester found a design bug: a BUY with the commission in base adds only the net quantity on Binance spot, so a round trip never closed. The lead fixed it (net quantity, explicit `base_asset`/`quote_asset`). The tests were updated to real spot sequences, for example buy 1 with a 0.001 BTC fee, hold 0.999, sell 0.999.

**Known limits and notes:**

- BNB commissions are valued only when a `bnb_price` is given, otherwise as 0.
- A commission in an asset that is neither base, quote nor BNB counts as 0.
- Monthly returns attribute each period's return to the month of the candle that ends it.
- `net_profit` is final equity minus initial equity. Gross profit and loss come from closed round trips.
- A drawdown or run-up of zero is reported as `null`.
