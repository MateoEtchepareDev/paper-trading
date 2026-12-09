from collections.abc import Sequence
from dataclasses import asdict, dataclass
from math import fsum
from typing import Any

from papertrading.domain.metrics import risk, significance
from papertrading.domain.metrics.returns import (
    MonthReturn,
    YearReturn,
    cagr_pct,
    max_run_up_pct,
    monthly_returns,
    pct_change,
    period_returns,
    yearly_returns,
)
from papertrading.domain.metrics.round_trips import (
    POSITION_EPS,
    Assets,
    RoundTrip,
    build_round_trips,
    fill_fee_quote,
    signed_qty,
)
from papertrading.domain.metrics.trades import TradeStats, concentration, trade_stats
from papertrading.domain.models import Candle, Fill


@dataclass(frozen=True)
class MetricsInput:
    """Everything compute_metrics needs. ``equity`` and ``candles`` share the same times.

    ``bnb_price`` values BNB commissions in quote units; when None, BNB commissions are ignored.
    """

    equity: Sequence[tuple[int, float]]
    candles: Sequence[Candle]
    fills: Sequence[Fill]
    initial_equity: float
    periods_per_year: float
    days_per_year: float = 365.0
    risk_free_annual: float = 0.0
    outlier_sigma: float = 3.0
    bnb_price: float | None = None
    base_asset: str | None = None
    quote_asset: str | None = None
    dust_qty: float = 0.0  # positions at or below this (one lot step) count as flat


@dataclass(frozen=True)
class Metrics:
    total_return_pct: float | None
    final_equity: float
    annual_return_pct: float | None
    buy_and_hold_return_pct: float | None
    gross_profit: float
    gross_loss: float
    net_profit: float
    fees_paid: float
    max_run_up_pct: float | None
    monthly_returns: list[MonthReturn]
    yearly_returns: list[YearReturn]
    annual_volatility_pct: float | None
    max_drawdown_pct: float | None
    max_drawdown_duration_bars: int | None
    max_drawdown_duration_days: float | None
    sharpe: float | None
    sortino: float | None
    calmar: float | None
    trades_all: TradeStats
    trades_long: TradeStats
    trades_short: TradeStats
    time_in_market_pct: float | None
    max_position_qty: float
    max_position_value: float
    outlier_trades: int
    outlier_pnl: float
    outlier_share_of_net_pct: float | None
    net_without_outliers: float
    alpha_annual_pct: float | None
    beta: float | None
    correlation: float | None
    open_round_trip: RoundTrip | None
    bars: int
    start_time: int | None
    end_time: int | None
    sharpe_per_period: float | None = None
    skew: float | None = None
    kurtosis: float | None = None
    psr: float | None = None
    t_stat: float | None = None
    return_ci_low_pct: float | None = None
    return_ci_high_pct: float | None = None
    deflated_sharpe: float | None = None  # filled by the application (needs the attempts)
    attempts: int | None = None  # filled by the application
    ambiguous_candles: int = 0  # F23: candles where two exits of one OCO could both trigger
    magnifier_resolved: int = 0  # F23: ambiguous candles decided from the smaller candles
    magnifier_missing: int = 0  # F23: smaller candles missing, the worse outcome assumed
    magnifier_still_ambiguous: int = 0  # F23: both exits inside one smaller candle
    funding_paid: float = 0.0  # F25: funding the futures positions paid, in quote units
    funding_received: float = 0.0  # F25: funding the futures positions received
    liquidations: int = 0  # F25: positions closed by liquidation
    max_leverage_used: float = 0.0  # F25: largest gross notional over equity, 0 for spot

    def to_dict(self) -> dict[str, Any]:
        """Snake_case keys, numbers or None. Nested groups and lists become dicts and lists."""
        return asdict(self)


def compute_metrics(inp: MetricsInput) -> Metrics:
    _validate(inp)
    times = [time for time, _ in inp.equity]
    values = [value for _, value in inp.equity]
    candle_times = [candle.t for candle in inp.candles]
    closes = [candle.c for candle in inp.candles]
    if times != candle_times:
        raise ValueError("equity and candles must have the same times")

    assets = Assets(inp.base_asset, inp.quote_asset)
    closed, open_rt = build_round_trips(
        inp.fills, candle_times, inp.bnb_price, assets, inp.dust_qty
    )
    returns = period_returns(values)
    bench_returns = period_returns(closes)
    rf = risk.per_period_risk_free(inp.risk_free_annual, inp.periods_per_year)
    final = values[-1] if values else inp.initial_equity
    start = times[0] if times else None
    end = times[-1] if times else None
    annual = (
        cagr_pct(inp.initial_equity, final, start, end, inp.days_per_year)
        if start is not None and end is not None
        else None
    )
    drawdown = risk.max_drawdown(times, values)
    max_dd = drawdown.max_pct if drawdown is not None else None
    bench = risk.benchmark(returns, bench_returns, inp.periods_per_year)
    conc = concentration(closed, inp.outlier_sigma)
    ci = significance.bootstrap_return_ci([trip.return_pct / 100.0 for trip in closed])
    max_qty, max_value = _max_position(inp.fills, assets)
    pnls = [trip.pnl for trip in closed]
    gross_profit = fsum(pnl for pnl in pnls if pnl > 0)
    gross_loss = fsum(pnl for pnl in pnls if pnl < 0)
    fees_paid = fsum(fill_fee_quote(fill, inp.bnb_price, assets) for fill in inp.fills)
    return Metrics(
        total_return_pct=pct_change(inp.initial_equity, final) if values else None,
        final_equity=final,
        annual_return_pct=annual,
        buy_and_hold_return_pct=pct_change(closes[0], closes[-1]) if closes else None,
        gross_profit=gross_profit,
        gross_loss=gross_loss,
        net_profit=final - inp.initial_equity,
        fees_paid=fees_paid,
        max_run_up_pct=max_run_up_pct(values),
        monthly_returns=monthly_returns(times, returns),
        yearly_returns=yearly_returns(times, returns),
        annual_volatility_pct=risk.annual_volatility_pct(returns, inp.periods_per_year),
        max_drawdown_pct=max_dd,
        max_drawdown_duration_bars=drawdown.bars if drawdown is not None else None,
        max_drawdown_duration_days=drawdown.days if drawdown is not None else None,
        sharpe=risk.sharpe(returns, rf, inp.periods_per_year),
        sortino=risk.sortino(returns, rf, inp.periods_per_year),
        calmar=risk.calmar(annual, max_dd),
        trades_all=trade_stats(closed),
        trades_long=trade_stats([trip for trip in closed if trip.direction == "long"]),
        trades_short=trade_stats([trip for trip in closed if trip.direction == "short"]),
        time_in_market_pct=time_in_market(inp.fills, candle_times, assets, inp.dust_qty),
        max_position_qty=max_qty,
        max_position_value=max_value,
        outlier_trades=conc.outlier_trades,
        outlier_pnl=conc.outlier_pnl,
        outlier_share_of_net_pct=conc.outlier_share_of_net_pct,
        net_without_outliers=conc.net_without_outliers,
        alpha_annual_pct=bench.alpha_annual_pct,
        beta=bench.beta,
        correlation=bench.correlation,
        open_round_trip=open_rt,
        bars=len(candle_times),
        start_time=start,
        end_time=end,
        sharpe_per_period=significance.sharpe_per_period(returns),
        skew=significance.skewness(returns),
        kurtosis=significance.kurtosis(returns),
        psr=_psr_at_zero(returns),
        t_stat=significance.t_statistic([trip.pnl for trip in closed]),
        return_ci_low_pct=None if ci is None else ci[0],
        return_ci_high_pct=None if ci is None else ci[1],
    )


def _psr_at_zero(returns: Sequence[float]) -> float | None:
    sr = significance.sharpe_per_period(returns)
    g3 = significance.skewness(returns)
    g4 = significance.kurtosis(returns)
    if sr is None or g3 is None or g4 is None:
        return None
    return significance.probabilistic_sharpe(sr, 0.0, len(returns), g3, g4)


def _validate(inp: MetricsInput) -> None:
    if inp.periods_per_year <= 0 or inp.days_per_year <= 0:
        raise ValueError("periods_per_year and days_per_year must be greater than 0")


def _max_position(fills: Sequence[Fill], assets: Assets) -> tuple[float, float]:
    """Largest absolute position, and its value at the fill price that reached it."""
    position = 0.0
    max_qty = 0.0
    max_value = 0.0
    for fill in sorted(fills, key=lambda item: item.time):
        position += signed_qty(fill, assets)
        size = abs(position)
        max_qty = max(max_qty, size)
        max_value = max(max_value, size * float(fill.price))
    return max_qty, max_value


def time_in_market(
    fills: Sequence[Fill], candle_times: Sequence[int], assets: Assets, dust: float = 0.0
) -> float | None:
    """Share of candle closes with a non-zero position (fills at or before the close count)."""
    if not candle_times:
        return None
    ordered = sorted(fills, key=lambda item: item.time)
    position = 0.0
    next_fill = 0
    invested = 0
    for time in candle_times:
        while next_fill < len(ordered) and ordered[next_fill].time <= time:
            position += signed_qty(ordered[next_fill], assets)
            next_fill += 1
        if abs(position) > max(POSITION_EPS, dust):
            invested += 1
    return invested / len(candle_times) * 100.0
