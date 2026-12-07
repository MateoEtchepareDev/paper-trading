from collections.abc import Sequence
from dataclasses import dataclass
from math import fsum
from statistics import fmean, pstdev

from papertrading.domain.metrics.round_trips import RoundTrip

OUTLIER_MIN_TRADES = 5


@dataclass(frozen=True)
class TradeStats:
    trades: int
    win_rate_pct: float | None
    avg_win: float | None
    avg_loss: float | None
    win_loss_ratio: float | None
    profit_factor: float | None
    expectancy: float | None
    largest_win: float | None
    largest_loss: float | None
    largest_win_pct_of_gross_profit: float | None
    largest_loss_pct_of_gross_loss: float | None
    avg_bars_in_wins: float | None
    avg_bars_in_losses: float | None
    worst_losing_streak: int


@dataclass(frozen=True)
class Concentration:
    outlier_trades: int
    outlier_pnl: float
    outlier_share_of_net_pct: float | None
    net_without_outliers: float


def trade_stats(trips: Sequence[RoundTrip]) -> TradeStats:
    """Statistics for a group of closed round trips. Losses are negative numbers."""
    wins = [trip for trip in trips if trip.pnl > 0]
    losses = [trip for trip in trips if trip.pnl < 0]
    gross_profit = fsum(trip.pnl for trip in wins)
    gross_loss = fsum(trip.pnl for trip in losses)
    avg_win = fmean([trip.pnl for trip in wins]) if wins else None
    avg_loss = fmean([trip.pnl for trip in losses]) if losses else None
    return TradeStats(
        trades=len(trips),
        win_rate_pct=len(wins) / len(trips) * 100.0 if trips else None,
        avg_win=avg_win,
        avg_loss=avg_loss,
        win_loss_ratio=_ratio(avg_win, avg_loss),
        profit_factor=gross_profit / abs(gross_loss) if gross_loss < 0 else None,
        expectancy=fmean([trip.pnl for trip in trips]) if trips else None,
        largest_win=max(trip.pnl for trip in wins) if wins else None,
        largest_loss=min(trip.pnl for trip in losses) if losses else None,
        largest_win_pct_of_gross_profit=_share(
            max(trip.pnl for trip in wins) if wins else None, gross_profit
        ),
        largest_loss_pct_of_gross_loss=_share(
            min(trip.pnl for trip in losses) if losses else None, gross_loss
        ),
        avg_bars_in_wins=fmean([trip.bars for trip in wins]) if wins else None,
        avg_bars_in_losses=fmean([trip.bars for trip in losses]) if losses else None,
        worst_losing_streak=_worst_streak([trip.pnl < 0 for trip in trips]),
    )


def concentration(trips: Sequence[RoundTrip], sigma: float) -> Concentration:
    """Trades whose P&L is more than ``sigma`` standard deviations from the mean.

    Needs at least OUTLIER_MIN_TRADES round trips and a non-zero spread, otherwise there are
    no outliers.
    """
    pnls = [trip.pnl for trip in trips]
    net = fsum(pnls)
    flagged = _outliers(pnls, sigma)
    outlier_pnl = fsum(flagged)
    return Concentration(
        outlier_trades=len(flagged),
        outlier_pnl=outlier_pnl,
        outlier_share_of_net_pct=_share(outlier_pnl, net),
        net_without_outliers=net - outlier_pnl,
    )


def _outliers(pnls: Sequence[float], sigma: float) -> list[float]:
    if len(pnls) < OUTLIER_MIN_TRADES:
        return []
    centre = fmean(pnls)
    spread = pstdev(pnls)
    if spread == 0:
        return []
    return [pnl for pnl in pnls if abs(pnl - centre) > sigma * spread]


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or not denominator:
        return None
    return numerator / abs(denominator)


def _share(part: float | None, whole: float) -> float | None:
    if part is None or whole == 0:
        return None
    return part / whole * 100.0


def _worst_streak(is_loss: Sequence[bool]) -> int:
    worst = 0
    current = 0
    for loss in is_loss:
        current = current + 1 if loss else 0
        worst = max(worst, current)
    return worst
