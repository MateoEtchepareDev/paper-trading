"""Plain-words warnings for a run, ordered by importance (the summary shows the first ones)."""

from collections.abc import Sequence
from typing import Literal

from papertrading.domain.metrics.report import Metrics

HoldoutState = Literal["not_applicable", "off", "unchecked", "checked"]

MIN_ROUND_TRIPS = 30
DSR_THRESHOLD = 0.95
LARGEST_WIN_SHARE_PCT = 50.0
T_THRESHOLD = 2.0
UNSEEN_DATA_WARNING = "not validated on unseen data; the result may not hold on new data"
UNCHECKED_WARNING = "not yet checked on the holdout; call validate_on_holdout"


def run_warnings(
    metrics: Metrics | None,
    holdout: HoldoutState,
    operational: Sequence[str],
) -> list[str]:
    """All warnings of a run: the statistical ones, then the operational ones, then holdout."""
    found: list[str] = []
    if metrics is not None:
        found.extend(_statistical(metrics))
    found.extend(operational)
    found.extend(_holdout(holdout))
    return found


def look_warning(looks: int) -> str | None:
    if looks < 2:
        return None
    return f"the holdout has been used {looks} times; each look makes it less trustworthy"


def _statistical(m: Metrics) -> list[str]:
    found: list[str] = []
    trades = m.trades_all.trades
    if (
        m.deflated_sharpe is not None
        and m.attempts is not None
        and m.deflated_sharpe < DSR_THRESHOLD
    ):
        found.append(
            f"after {_attempts_text(m.attempts)} on this data, the chance that the true "
            f"Sharpe is above zero is {m.deflated_sharpe * 100:.0f}%"
        )
    if trades < MIN_ROUND_TRIPS:
        found.append(f"only {trades} round trip(s); fewer than {MIN_ROUND_TRIPS} is weak evidence")
    if m.outlier_trades > 0 and m.net_profit > 0 and m.net_without_outliers < 0:
        found.append(
            f"the profit comes from {m.outlier_trades} outlier trade(s); without them the net "
            f"is -{abs(m.net_without_outliers):.2f}"
        )
    share = m.trades_all.largest_win_pct_of_gross_profit
    if share is not None and share > LARGEST_WIN_SHARE_PCT:
        found.append(f"the largest win is {share:.0f}% of the gross profit")
    if m.t_stat is not None and trades >= MIN_ROUND_TRIPS and abs(m.t_stat) < T_THRESHOLD:
        found.append(f"the average trade is not clearly different from zero (t = {m.t_stat:.1f})")
    return found


def _holdout(state: HoldoutState) -> list[str]:
    if state == "off":
        return [UNSEEN_DATA_WARNING]
    if state == "unchecked":
        return [UNCHECKED_WARNING]
    return []


def _attempts_text(attempts: int) -> str:
    return f"{attempts} attempt" if attempts == 1 else f"{attempts} attempts"
