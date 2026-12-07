"""Plain-words warnings for a run, ordered by importance (the summary shows the first ones).

Each warning is a Notice: a stable code, the English message the MCP tools show, and the values
the web app needs to translate it and format the numbers."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from papertrading.domain.metrics.report import Metrics

HoldoutState = Literal["not_applicable", "off", "unchecked", "checked"]
NoticeValue = float | int | str

MIN_ROUND_TRIPS = 30
DSR_THRESHOLD = 0.95
LARGEST_WIN_SHARE_PCT = 50.0
T_THRESHOLD = 2.0
UNSEEN_DATA_WARNING = "not validated on unseen data; the result may not hold on new data"
UNCHECKED_WARNING = "not yet checked on the holdout; call validate_on_holdout"


@dataclass(frozen=True)
class Notice:
    code: str
    message: str
    values: dict[str, NoticeValue] = field(default_factory=dict[str, NoticeValue])


def run_notices(
    metrics: Metrics | None,
    holdout: HoldoutState,
    operational: Sequence[Notice],
) -> list[Notice]:
    """All notices of a run: the statistical ones, then the operational ones, then holdout."""
    found: list[Notice] = []
    if metrics is not None:
        found.extend(_statistical(metrics))
    found.extend(operational)
    found.extend(_holdout(holdout))
    return found


def run_warnings(
    metrics: Metrics | None,
    holdout: HoldoutState,
    operational: Sequence[str],
) -> list[str]:
    """The English messages of run_notices, for callers that only need text."""
    notes = [Notice("note", text) for text in operational]
    return [notice.message for notice in run_notices(metrics, holdout, notes)]


def look_notice(looks: int) -> Notice | None:
    if looks < 2:
        return None
    return Notice(
        "holdout_looks",
        f"the holdout has been used {looks} times; each look makes it less trustworthy",
        {"looks": looks},
    )


def look_warning(looks: int) -> str | None:
    notice = look_notice(looks)
    return None if notice is None else notice.message


def _statistical(m: Metrics) -> list[Notice]:
    found: list[Notice] = []
    trades = m.trades_all.trades
    if (
        m.deflated_sharpe is not None
        and m.attempts is not None
        and m.deflated_sharpe < DSR_THRESHOLD
    ):
        chance = round(m.deflated_sharpe * 100)
        found.append(
            Notice(
                "deflated_sharpe_low",
                f"after {_attempts_text(m.attempts)} on this data, the chance that the true "
                f"Sharpe is above zero is {chance}%",
                {"attempts": m.attempts, "chance_pct": chance},
            )
        )
    if trades < MIN_ROUND_TRIPS:
        found.append(
            Notice(
                "few_round_trips",
                f"only {trades} round trip(s); fewer than {MIN_ROUND_TRIPS} is weak evidence",
                {"trades": trades, "minimum": MIN_ROUND_TRIPS},
            )
        )
    if m.outlier_trades > 0 and m.net_profit > 0 and m.net_without_outliers < 0:
        found.append(
            Notice(
                "profit_from_outliers",
                f"the profit comes from {m.outlier_trades} outlier trade(s); without them the net "
                f"is -{abs(m.net_without_outliers):.2f}",
                {"outliers": m.outlier_trades, "net_without_outliers": m.net_without_outliers},
            )
        )
    share = m.trades_all.largest_win_pct_of_gross_profit
    if share is not None and share > LARGEST_WIN_SHARE_PCT:
        found.append(
            Notice(
                "largest_win_share",
                f"the largest win is {share:.0f}% of the gross profit",
                {"share_pct": round(share)},
            )
        )
    if m.t_stat is not None and trades >= MIN_ROUND_TRIPS and abs(m.t_stat) < T_THRESHOLD:
        found.append(
            Notice(
                "t_stat_low",
                f"the average trade is not clearly different from zero (t = {m.t_stat:.1f})",
                {"t_stat": m.t_stat},
            )
        )
    return found


def _holdout(state: HoldoutState) -> list[Notice]:
    if state == "off":
        return [Notice("holdout_off", UNSEEN_DATA_WARNING)]
    if state == "unchecked":
        return [Notice("holdout_unchecked", UNCHECKED_WARNING)]
    return []


def _attempts_text(attempts: int) -> str:
    return f"{attempts} attempt" if attempts == 1 else f"{attempts} attempts"
