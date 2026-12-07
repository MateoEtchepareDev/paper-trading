"""Tester checks for F07 metrics, computed independently (plain math and NumPy).

Nothing here reuses the builder's helpers or expected values.
"""

import json
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import numpy as np
import pytest

from papertrading.domain.metrics import MetricsInput, build_round_trips, compute_metrics
from papertrading.domain.models import Candle, Fill, Side

HOUR = 3_600_000
DAY = 86_400_000
PPY = 365.0 * 24.0
FEE = 0.001


def utc_ms(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, tzinfo=UTC).timestamp() * 1000)


START = utc_ms(2026, 1, 1)


def make_fill(
    fid: int,
    side: Side,
    qty: float,
    price: float,
    commission: float,
    asset: str,
    time: int,
    symbol: str = "BTCUSDT",
) -> Fill:
    return Fill(
        trade_id=fid,
        order_id=fid,
        symbol=symbol,
        side=side,
        price=Decimal(repr(price)),
        qty=Decimal(repr(qty)),
        quote_qty=Decimal(repr(qty * price)),
        commission=Decimal(repr(commission)),
        commission_asset=asset,
        is_maker=False,
        time=time,
    )


def candles_for(times: Sequence[int], closes: Sequence[float]) -> list[Candle]:
    return [Candle(t=t, o=c, h=c, l=c, c=c, v=1.0) for t, c in zip(times, closes, strict=True)]


# ---------------------------------------------------------------- realistic case


def _is_base(leg: int, trip: int) -> bool:
    """Whether a leg's commission is paid in BTC (base) rather than USDT (quote)."""
    return (leg + trip) % 2 == 1


def realistic(n: int, seed: int = 7) -> dict[str, Any]:
    """n hourly candles from START; 10 long round trips with fees in quote and in base.

    Each trip: buy 0.6s, buy 0.3s (add), sell 0.4s (reduce), sell the rest (full exit).
    Fee value is FEE * notional for every fill; the asset is USDT (quote) or BTC (base).
    A BUY with a base-asset fee adds only qty - fee to the position (spot), so the exit sells
    exactly the net quantity held. The base fee is already in the lost quantity, so it is not
    deducted from cash again. Equity = cash + position * close.
    """
    rng = np.random.default_rng(seed)
    steps = rng.normal(0.0002, 0.006, n)
    steps[0] = 0.0
    closes = [float(x) for x in 30_000.0 * np.exp(np.cumsum(steps))]
    times = [START + i * HOUR for i in range(n)]

    fills: list[Fill] = []
    trips: list[dict[str, Any]] = []
    events_by_idx: list[list[tuple[float, float]]] = [[] for _ in range(n)]  # (cash, position)
    fid = 0
    for k in range(10):
        e = 10 + 45 * k
        s = 0.5 + 0.1 * k
        buy_legs = [(e, 0.6 * s, 0), (e + 5, 0.3 * s, 1)]
        held_after_buys = sum(q - (FEE * q if _is_base(j, k) else 0.0) for _, q, j in buy_legs)
        sell_legs = [(e + 15, 0.4 * s, 2), (e + 25, held_after_buys - 0.4 * s, 3)]
        legs = [(idx, Side.BUY, q, j) for idx, q, j in buy_legs] + [
            (idx, Side.SELL, q, j) for idx, q, j in sell_legs
        ]
        entry_qty = entry_notional = exit_qty = exit_notional = fees = 0.0
        for idx, side, qty, j in legs:
            price = closes[idx]
            value = FEE * qty * price
            base = _is_base(j, k)
            fid += 1
            commission = FEE * qty if base else value
            fills.append(
                make_fill(fid, side, qty, price, commission, "BTC" if base else "USDT", times[idx])
            )
            fees += value
            if side is Side.BUY:
                held = qty - (FEE * qty if base else 0.0)
                cash_change = -qty * price - (0.0 if base else value)
                entry_qty += held
                entry_notional += held * price
            else:
                held = -qty
                cash_change = qty * price - value
                exit_qty += qty
                exit_notional += qty * price
            events_by_idx[idx].append((cash_change, held))
        pnl = exit_notional - entry_notional - fees
        trips.append(
            {
                "pnl": pnl,
                "return_pct": pnl / entry_notional * 100,
                "fees": fees,
                "bars": 25,
                "entry_price": entry_notional / entry_qty,
                "exit_price": exit_notional / exit_qty,
                "entry_time": times[e],
                "exit_time": times[e + 25],
                "max_qty": entry_qty,
                "entry_idx": e,
                "exit_idx": e + 25,
            }
        )

    cash = 10_000.0
    pos = 0.0
    equity: list[float] = []
    in_market: list[bool] = []
    for idx in range(n):
        for cash_change, held in events_by_idx[idx]:
            cash += cash_change
            pos += held
        equity.append(cash + pos * closes[idx])
        in_market.append(pos > 1e-12)

    return {
        "times": times,
        "closes": closes,
        "equity": equity,
        "in_market": in_market,
        "fills": fills,
        "trips": trips,
        "initial": 10_000.0,
        "cash_final": cash,
    }


def run_case(case: dict[str, Any], rf: float = 0.0) -> Any:
    return compute_metrics(
        MetricsInput(
            equity=list(zip(case["times"], case["equity"], strict=True)),
            candles=candles_for(case["times"], case["closes"]),
            fills=case["fills"],
            initial_equity=case["initial"],
            periods_per_year=PPY,
            days_per_year=365.0,
            risk_free_annual=rf,
        )
    )


def expected_metrics(case: dict[str, Any], rf: float = 0.0) -> dict[str, Any]:
    eq = np.asarray(case["equity"], dtype=float)
    cl = np.asarray(case["closes"], dtype=float)
    times = case["times"]
    n = len(eq)
    initial = case["initial"]
    r = eq[1:] / eq[:-1] - 1.0
    b = cl[1:] / cl[:-1] - 1.0
    rf_per = (1.0 + rf) ** (1.0 / PPY) - 1.0
    days = (times[-1] - times[0]) / DAY
    out: dict[str, Any] = {}
    out["total_return_pct"] = (eq[-1] / initial - 1.0) * 100
    out["final_equity"] = eq[-1]
    out["cagr_pct"] = ((eq[-1] / initial) ** (365.0 / days) - 1.0) * 100
    out["buy_and_hold_return_pct"] = (cl[-1] / cl[0] - 1.0) * 100
    out["annual_volatility_pct"] = float(r.std()) * math.sqrt(PPY) * 100
    out["sharpe"] = float((r.mean() - rf_per) / r.std() * math.sqrt(PPY))
    downside = math.sqrt(float(np.mean(np.minimum(r - rf_per, 0.0) ** 2)))
    out["sortino"] = float((r.mean() - rf_per) / downside * math.sqrt(PPY))
    peak = np.maximum.accumulate(eq)
    out["max_drawdown_pct"] = float(np.min(eq / peak - 1.0)) * 100
    # longest run of candles strictly below the running peak
    best = cur = 0
    best_end = -1
    for i in range(n):
        if eq[i] < peak[i]:
            cur += 1
            if cur > best:
                best, best_end = cur, i
        else:
            cur = 0
    start_peak = best_end - best  # last candle at the peak before the run
    out["dd_bars"] = best
    out["dd_days"] = (times[best_end] - times[start_peak]) / DAY
    out["max_run_up_pct"] = float(np.max(eq / np.minimum.accumulate(eq) - 1.0)) * 100
    out["calmar"] = out["cagr_pct"] / abs(out["max_drawdown_pct"])
    beta = float(np.cov(r, b, ddof=0)[0, 1] / np.var(b))
    out["beta"] = beta
    out["alpha_annual_pct"] = float((r.mean() - beta * b.mean()) * PPY * 100)
    out["correlation"] = float(np.corrcoef(r, b)[0, 1])
    out["time_in_market_pct"] = sum(case["in_market"]) / n * 100
    # round trip statistics
    pnls = np.array([t["pnl"] for t in case["trips"]])
    wins = pnls[pnls > 0]
    losses = pnls[pnls < 0]
    out["trades"] = len(pnls)
    out["win_rate_pct"] = len(wins) / len(pnls) * 100
    out["profit_factor"] = wins.sum() / abs(losses.sum())
    out["expectancy"] = pnls.mean()
    out["avg_win"] = wins.mean()
    out["avg_loss"] = losses.mean()
    out["largest_win_pct_of_gross_profit"] = wins.max() / wins.sum() * 100
    out["gross_profit"] = wins.sum()
    out["gross_loss"] = losses.sum()
    out["net_profit"] = pnls.sum()
    out["fees_paid"] = sum(t["fees"] for t in case["trips"])
    out["avg_bars_in_wins"] = float(
        np.mean([t["bars"] for t, p in zip(case["trips"], pnls, strict=True) if p > 0])
    )
    streak = cur_s = 0
    for p in pnls:
        cur_s = cur_s + 1 if p < 0 else 0
        streak = max(streak, cur_s)
    out["worst_losing_streak"] = streak
    sigma = float(pnls.std())
    out["outlier_trades"] = int(np.sum(np.abs(pnls - pnls.mean()) > 3.0 * sigma))
    return out


def approx(value: float) -> Any:
    return pytest.approx(value, rel=1e-9, abs=1e-12)


REALISTIC = realistic(500)
REALISTIC_1000 = realistic(1000)


# ---------------------------------------------------------------- AC2 realistic battery


def test_realistic_case_is_consistent() -> None:
    # sanity of the tester's own construction: flat at the end, equity identity holds
    assert REALISTIC["in_market"][-1] is False
    assert REALISTIC["equity"][-1] == approx(REALISTIC["cash_final"])
    assert REALISTIC["cash_final"] - 10_000.0 == approx(sum(t["pnl"] for t in REALISTIC["trips"]))


def test_realistic_round_trips_match_hand_model() -> None:
    closed, open_rt = build_round_trips(REALISTIC["fills"], REALISTIC["times"])
    assert open_rt is None
    assert len(closed) == 10
    for got, want in zip(
        sorted(closed, key=lambda x: x.entry_time), REALISTIC["trips"], strict=True
    ):
        assert got.direction == "long"
        assert got.entry_time == want["entry_time"]
        assert got.exit_time == want["exit_time"]
        assert got.entry_price == approx(want["entry_price"])
        assert got.exit_price == approx(want["exit_price"])
        assert got.max_qty == approx(want["max_qty"])
        assert got.pnl == approx(want["pnl"])
        assert got.return_pct == approx(want["return_pct"])
        assert got.fees == approx(want["fees"])
        assert got.bars == want["bars"]


def test_realistic_metrics_match_numpy() -> None:
    m = run_case(REALISTIC)
    e = expected_metrics(REALISTIC)
    assert m.total_return_pct == approx(e["total_return_pct"])
    assert m.final_equity == approx(e["final_equity"])
    assert m.annual_return_pct == approx(e["cagr_pct"])
    assert m.buy_and_hold_return_pct == approx(e["buy_and_hold_return_pct"])
    assert m.annual_volatility_pct == approx(e["annual_volatility_pct"])
    assert m.sharpe == approx(e["sharpe"])
    assert m.sortino == approx(e["sortino"])
    assert m.max_drawdown_pct == approx(e["max_drawdown_pct"])
    assert m.max_drawdown_duration_bars == e["dd_bars"]
    assert m.max_drawdown_duration_days == approx(e["dd_days"])
    assert m.max_run_up_pct == approx(e["max_run_up_pct"])
    assert m.calmar == approx(e["calmar"])
    assert m.beta == approx(e["beta"])
    assert m.alpha_annual_pct == approx(e["alpha_annual_pct"])
    assert m.correlation == approx(e["correlation"])
    assert m.time_in_market_pct == approx(e["time_in_market_pct"])
    assert m.gross_profit == approx(e["gross_profit"])
    assert m.gross_loss == approx(e["gross_loss"])
    assert m.net_profit == approx(e["net_profit"])
    assert m.fees_paid == approx(e["fees_paid"])
    t = m.trades_all
    assert t.trades == e["trades"]
    assert t.win_rate_pct == approx(e["win_rate_pct"])
    assert t.profit_factor == approx(e["profit_factor"])
    assert t.expectancy == approx(e["expectancy"])
    assert t.avg_win == approx(e["avg_win"])
    assert t.avg_loss == approx(e["avg_loss"])
    assert t.largest_win_pct_of_gross_profit == approx(e["largest_win_pct_of_gross_profit"])
    assert t.avg_bars_in_wins == approx(e["avg_bars_in_wins"])
    assert t.worst_losing_streak == e["worst_losing_streak"]
    assert m.outlier_trades == e["outlier_trades"]


def test_realistic_sharpe_with_risk_free_5pct() -> None:
    m = run_case(REALISTIC, rf=0.05)
    e = expected_metrics(REALISTIC, rf=0.05)
    assert m.sharpe == approx(e["sharpe"])
    assert m.sortino == approx(e["sortino"])


def test_monthly_jan_feb_across_month_boundary() -> None:
    case = REALISTIC_1000
    m = run_case(case)
    eq = case["equity"]
    times = case["times"]
    jan_last = max(
        i for i, t in enumerate(times) if datetime.fromtimestamp(t / 1000, UTC).month == 1
    )
    feb_last = len(times) - 1
    jan_want = eq[jan_last] / case["initial"] - 1.0
    feb_want = eq[feb_last] / eq[jan_last] - 1.0
    got = {(x.year, x.month): x.return_pct for x in m.monthly_returns}
    assert got[(2026, 1)] == approx(jan_want * 100)
    assert got[(2026, 2)] == approx(feb_want * 100)
    assert m.yearly_returns[0].return_pct == approx((eq[-1] / case["initial"] - 1.0) * 100)


def test_year_boundary_compounding() -> None:
    rng = np.random.default_rng(3)
    n = 400
    times = [utc_ms(2025, 12, 25) + i * HOUR for i in range(n)]
    eq = [float(x) for x in 10_000.0 * np.cumprod(1.0 + rng.normal(0.0, 0.004, n))]
    closes = [float(x) for x in 100.0 * np.cumprod(1.0 + rng.normal(0.0, 0.004, n))]
    m = compute_metrics(
        MetricsInput(
            equity=list(zip(times, eq, strict=True)),
            candles=candles_for(times, closes),
            fills=[],
            initial_equity=10_000.0,
            periods_per_year=PPY,
        )
    )
    dec_last = max(
        i for i, t in enumerate(times) if datetime.fromtimestamp(t / 1000, UTC).year == 2025
    )
    got_m = {(x.year, x.month): x.return_pct for x in m.monthly_returns}
    assert got_m[(2025, 12)] == approx((eq[dec_last] / eq[0] - 1.0) * 100)
    assert got_m[(2026, 1)] == approx((eq[-1] / eq[dec_last] - 1.0) * 100)
    got_y = {x.year: x.return_pct for x in m.yearly_returns}
    assert got_y[2025] == approx((eq[dec_last] / eq[0] - 1.0) * 100)
    assert got_y[2026] == approx((eq[-1] / eq[dec_last] - 1.0) * 100)


# ---------------------------------------------------------------- AC1 hand-worked round trips


def test_ac1_hand_worked_scale_in_out_and_open_trip() -> None:
    # long 1 @100 (fee 0.1 USDT), add 1 @110 (fee 0.001 BTC = 0.11, so 0.999 BTC is received),
    # reduce 1 @120 (fee 0.2 USDT, 0.999 held left), full exit of the 0.999 held @130
    # (fee 0.003 BNB, valued at bnb_price 300 = 0.9 USDT when given)
    # then a new long 1 @140 (fee 0.14 USDT) left open at the end
    t = [START + i * HOUR for i in range(6)]
    fills = [
        make_fill(1, Side.BUY, 1, 100, 0.1, "USDT", t[0]),
        make_fill(2, Side.BUY, 1, 110, 0.001, "BTC", t[1]),
        make_fill(3, Side.SELL, 1, 120, 0.2, "USDT", t[2]),
        make_fill(4, Side.SELL, 0.999, 130, 0.003, "BNB", t[3]),
        make_fill(5, Side.BUY, 1, 140, 0.14, "USDT", t[4]),
    ]
    closed, open_rt = build_round_trips(fills, t)
    assert len(closed) == 1
    rt = closed[0]
    # BNB fee needs bnb_price for the exit fill, so check via compute_metrics below too
    assert rt.direction == "long"
    # entry: 1 @100 + 0.999 @110 = 209.89 over 1.999 held
    assert rt.entry_price == approx(209.89 / 1.999)
    # exit: 1 @120 + 0.999 @130 = 249.87 over 1.999 sold
    assert rt.exit_price == approx(249.87 / 1.999)
    assert rt.max_qty == approx(1.999)
    assert rt.entry_time == t[0] and rt.exit_time == t[3]
    assert rt.bars == 3
    assert rt.fees == approx(0.1 + 0.11 + 0.2 + 0.0)  # BNB ignored without a price
    assert rt.pnl == approx(249.87 - 209.89 - rt.fees)  # 39.57
    assert rt.return_pct == approx(rt.pnl / 209.89 * 100)
    assert open_rt is not None
    assert open_rt.direction == "long"
    assert open_rt.entry_price == approx(140.0)
    assert open_rt.exit_price == approx(140.0)
    assert open_rt.pnl == approx(-0.14)
    assert open_rt.bars == 0


def test_ac1_bnb_fee_valued_when_price_given() -> None:
    t = [START + i * HOUR for i in range(4)]
    fills = [
        make_fill(1, Side.BUY, 1, 100, 0.1, "USDT", t[0]),
        make_fill(2, Side.SELL, 1, 130, 0.003, "BNB", t[3]),
    ]
    closed, _ = build_round_trips(fills, t)  # no bnb price in build_round_trips: BNB ignored
    m = compute_metrics(
        MetricsInput(
            equity=[(x, 1000.0) for x in t],
            candles=candles_for(t, [100.0] * 4),
            fills=fills,
            initial_equity=1000.0,
            periods_per_year=PPY,
            bnb_price=300.0,
        )
    )
    assert m.fees_paid == approx(0.1 + 0.9)
    assert closed[0].fees == approx(0.1)
    assert m.trades_all.profit_factor is None  # single win, no losses


# ---------------------------------------------------------------- AC4 long / short split


def test_ac4_long_short_split_matches_all() -> None:
    t = [START + i * HOUR for i in range(8)]
    fills = [
        # short: sell 1 @100, buy back @90 (win 10 minus fees 0.19)
        make_fill(1, Side.SELL, 1, 100, 0.1, "USDT", t[0]),
        make_fill(2, Side.BUY, 1, 90, 0.09, "USDT", t[1]),
        # long: buy 1 @50, sell @45 (loss 5 minus fees 0.095)
        make_fill(3, Side.BUY, 1, 50, 0.05, "USDT", t[3]),
        make_fill(4, Side.SELL, 1, 45, 0.045, "USDT", t[4]),
    ]
    m = compute_metrics(
        MetricsInput(
            equity=[(x, 1000.0) for x in t],
            candles=candles_for(t, [100.0] * 8),
            fills=fills,
            initial_equity=1000.0,
            periods_per_year=PPY,
        )
    )
    assert m.trades_long.trades == 1
    assert m.trades_short.trades == 1
    assert m.trades_all.trades == 2
    assert m.trades_short.win_rate_pct == approx(100.0)
    assert m.trades_long.win_rate_pct == approx(0.0)
    assert m.trades_all.win_rate_pct == approx(50.0)
    short_pnl = 10.0 - 0.19
    long_pnl = -5.0 - 0.095
    assert m.trades_short.expectancy == approx(short_pnl)
    assert m.trades_long.expectancy == approx(long_pnl)
    assert m.trades_all.expectancy == approx((short_pnl + long_pnl) / 2)
    assert m.trades_all.profit_factor == approx(short_pnl / abs(long_pnl))
    assert m.trades_long.profit_factor == approx(0.0)
    assert m.trades_short.profit_factor is None
    assert m.trades_all.largest_win == approx(short_pnl)
    assert m.trades_all.largest_loss == approx(long_pnl)


# ---------------------------------------------------------------- crossing zero probe


def test_probe_crossing_zero_fill_splits_round_trip() -> None:
    t = [START + i * HOUR for i in range(3)]
    fills = [
        make_fill(1, Side.BUY, 1, 100, 1.0, "USDT", t[0]),
        make_fill(2, Side.SELL, 2, 110, 2.0, "USDT", t[1]),
    ]
    closed, open_rt = build_round_trips(fills, t)
    assert len(closed) == 1
    rt = closed[0]
    assert rt.direction == "long"
    assert rt.exit_price == approx(110.0)
    assert rt.fees == approx(1.0 + 1.0)  # sell fee split 1 (close) + 1 (rest)
    assert rt.pnl == approx(10.0 - 2.0)
    assert rt.bars == 1
    assert open_rt is not None
    assert open_rt.direction == "short"
    assert open_rt.max_qty == approx(1.0)
    assert open_rt.entry_price == approx(110.0)
    assert open_rt.fees == approx(1.0)
    assert open_rt.pnl == approx(-1.0)  # marked at last fill price, only its fee left


# ---------------------------------------------------------------- AC3 edge cases


def _flat_run(times: list[int], equity: list[float], closes: list[float], fills: list[Fill]) -> Any:
    return compute_metrics(
        MetricsInput(
            equity=list(zip(times, equity, strict=True)),
            candles=candles_for(times, closes),
            fills=fills,
            initial_equity=equity[0] if equity else 1000.0,
            periods_per_year=PPY,
        )
    )


def _assert_no_nan(obj: Any) -> None:
    if isinstance(obj, dict):
        for v in obj.values():
            _assert_no_nan(v)
    elif isinstance(obj, list):
        for v in obj:
            _assert_no_nan(v)
    elif isinstance(obj, float):
        assert math.isfinite(obj), obj


def test_ac3_no_trades_gives_none() -> None:
    rng = np.random.default_rng(11)
    closes = [float(x) for x in 100 + np.cumsum(rng.normal(0, 1, 50))]
    times = [START + i * HOUR for i in range(50)]
    m = _flat_run(times, closes, closes, [])
    for stats in (m.trades_all, m.trades_long, m.trades_short):
        assert stats.trades == 0
        assert stats.win_rate_pct is None
        assert stats.profit_factor is None
        assert stats.expectancy is None
        assert stats.avg_win is None and stats.avg_loss is None
        assert stats.largest_win is None and stats.largest_loss is None
    assert m.open_round_trip is None
    assert m.time_in_market_pct == 0.0
    assert m.outlier_trades == 0
    assert m.sharpe is not None  # equity still moves


def test_ac3_flat_equity_gives_none() -> None:
    times = [START + i * HOUR for i in range(30)]
    rng = np.random.default_rng(5)
    closes = [float(x) for x in 100 + np.cumsum(rng.normal(0, 1, 30))]
    m = _flat_run(times, [1000.0] * 30, closes, [])
    assert m.sharpe is None
    assert m.sortino is None
    assert m.annual_volatility_pct is None
    assert m.max_drawdown_pct is None
    assert m.max_drawdown_duration_bars is None
    assert m.max_drawdown_duration_days is None
    assert m.calmar is None
    assert m.max_run_up_pct is None
    assert m.correlation is None
    assert m.total_return_pct == approx(0.0)


def test_ac3_single_candle_gives_none() -> None:
    m = _flat_run([START], [1000.0], [100.0], [])
    assert m.sharpe is None
    assert m.sortino is None
    assert m.annual_volatility_pct is None
    assert m.annual_return_pct is None  # zero duration
    assert m.max_drawdown_pct is None
    assert m.beta is None
    assert m.alpha_annual_pct is None
    assert m.calmar is None
    assert m.bars == 1


def test_ac3_all_winning_trades_gives_none_for_losses() -> None:
    t = [START + i * HOUR for i in range(6)]
    fills = [
        make_fill(1, Side.BUY, 1, 100, 0.0, "USDT", t[0]),
        make_fill(2, Side.SELL, 1, 110, 0.0, "USDT", t[1]),
        make_fill(3, Side.BUY, 1, 100, 0.0, "USDT", t[2]),
        make_fill(4, Side.SELL, 1, 120, 0.0, "USDT", t[3]),
    ]
    equity = [1000.0, 1010.0, 1010.0, 1030.0, 1030.0, 1030.0]
    m = _flat_run(t, equity, [100.0, 110.0, 110.0, 120.0, 120.0, 120.0], fills)
    s = m.trades_all
    assert s.trades == 2
    assert s.win_rate_pct == approx(100.0)
    assert s.profit_factor is None
    assert s.avg_loss is None and s.largest_loss is None
    assert s.win_loss_ratio is None
    assert s.largest_loss_pct_of_gross_loss is None
    assert s.worst_losing_streak == 0
    assert m.max_drawdown_pct is None
    assert m.calmar is None
    assert m.max_drawdown_duration_bars is None


def test_ac6_json_serialisable_for_every_case() -> None:
    cases = [
        run_case(REALISTIC),
        run_case(REALISTIC_1000, rf=0.05),
        _flat_run([START], [1000.0], [100.0], []),
        _flat_run([START + i * HOUR for i in range(30)], [1000.0] * 30, [100.0] * 30, []),
    ]
    for m in cases:
        d = m.to_dict()
        json.dumps(d, allow_nan=False)
        _assert_no_nan(d)


# ---------------------------------------------------------------- fee asset probes


def test_probe_unknown_commission_asset_is_ignored() -> None:
    t = [START + i * HOUR for i in range(2)]
    fills = [
        make_fill(1, Side.BUY, 1, 100, 0.5, "ETH", t[0]),
        make_fill(2, Side.SELL, 1, 110, 0.0, "USDT", t[1]),
    ]
    closed, _ = build_round_trips(fills, t)
    assert closed[0].fees == approx(0.0)  # ETH commission counted as 0 (silently)
    assert closed[0].pnl == approx(10.0)


def test_probe_bnb_on_btcusdt_without_price_is_ignored() -> None:
    t = [START + i * HOUR for i in range(2)]
    fills = [
        make_fill(1, Side.BUY, 1, 100, 0.01, "BNB", t[0]),
        make_fill(2, Side.SELL, 1, 110, 0.0, "USDT", t[1]),
    ]
    closed, _ = build_round_trips(fills, t)
    assert closed[0].fees == approx(0.0)
    assert closed[0].pnl == approx(10.0)


def test_probe_bnbusdt_bnb_commission_valued_at_fill_price() -> None:
    t = [START + i * HOUR for i in range(2)]
    fills = [
        make_fill(1, Side.BUY, 1, 300, 0.001, "BNB", t[0], symbol="BNBUSDT"),
        make_fill(2, Side.SELL, 1, 310, 0.31, "USDT", t[1], symbol="BNBUSDT"),
    ]
    # BNB is the base asset here: buy 1 BNB with a 0.001 BNB fee holds 0.999 BNB, which is sold.
    # The 0.001 BNB fee is worth 0.001 * 300 USDT (fill price).
    fills = [
        make_fill(1, Side.BUY, 1, 300, 0.001, "BNB", t[0], symbol="BNBUSDT"),
        make_fill(2, Side.SELL, 0.999, 310, 0.31, "USDT", t[1], symbol="BNBUSDT"),
    ]
    closed, open_rt = build_round_trips(fills, t)  # bnb_price None
    assert open_rt is None
    assert closed[0].max_qty == approx(0.999)
    assert closed[0].fees == approx(0.3 + 0.31)
    assert closed[0].pnl == approx(309.69 - 299.7 - 0.61)  # 9.38


def test_probe_base_fee_on_buy_then_sell_net_qty_closes_trip() -> None:
    # Exchange-style: buy 1 BTC with 0.001 BTC fee, so 0.999 BTC is held; sell the held 0.999.
    # The trip closes with no residual position.
    t = [START + i * HOUR for i in range(3)]
    fills = [
        make_fill(1, Side.BUY, 1.0, 100, 0.001, "BTC", t[0]),
        make_fill(2, Side.SELL, 0.999, 110, 0.0, "USDT", t[1]),
    ]
    closed, open_rt = build_round_trips(fills, t)
    assert open_rt is None
    assert len(closed) == 1
    rt = closed[0]
    assert rt.direction == "long"
    assert rt.max_qty == approx(0.999)
    assert rt.exit_time == t[1]
    assert rt.fees == approx(0.1)  # 0.001 BTC at fill price 100
    assert rt.pnl == approx(109.89 - 99.9 - 0.1)  # 9.89


def test_explicit_assets_ignore_unrelated_commission_asset() -> None:
    # ETH is neither the base (BTC) nor the quote (USDT): valued 0, position unchanged
    t = [START + i * HOUR for i in range(2)]
    fills = [
        make_fill(1, Side.BUY, 1, 100, 0.5, "ETH", t[0]),
        make_fill(2, Side.SELL, 1, 110, 0.0, "USDT", t[1]),
    ]
    m = compute_metrics(
        MetricsInput(
            equity=[(x, 1000.0) for x in t],
            candles=candles_for(t, [100.0, 110.0]),
            fills=fills,
            initial_equity=1000.0,
            periods_per_year=PPY,
            base_asset="BTC",
            quote_asset="USDT",
        )
    )
    assert m.fees_paid == approx(0.0)
    assert m.max_position_qty == approx(1.0)
    assert m.open_round_trip is None
    assert m.trades_all.trades == 1
    assert m.trades_all.expectancy == approx(10.0)


def test_explicit_assets_match_inference_for_btcusdt() -> None:
    inferred = run_case(REALISTIC)
    explicit = compute_metrics(
        MetricsInput(
            equity=list(zip(REALISTIC["times"], REALISTIC["equity"], strict=True)),
            candles=candles_for(REALISTIC["times"], REALISTIC["closes"]),
            fills=REALISTIC["fills"],
            initial_equity=REALISTIC["initial"],
            periods_per_year=PPY,
            days_per_year=365.0,
            base_asset="BTC",
            quote_asset="USDT",
        )
    )
    assert explicit.to_dict() == inferred.to_dict()
