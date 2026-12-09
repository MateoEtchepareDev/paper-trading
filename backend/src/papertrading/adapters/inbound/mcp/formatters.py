"""Short text summaries for MCP results. Structured data is built next to them in tools.py."""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from papertrading.application.futures_backtest import run_futures_report
from papertrading.application.ports import TIMEFRAME_MS, DatasetInfo, RunRow
from papertrading.application.runs import RunRecord, code_hash
from papertrading.application.validate_holdout import HoldoutCheck
from papertrading.domain.errors import ErrorInfo
from papertrading.domain.metrics.report import Metrics
from papertrading.domain.metrics.round_trips import RoundTrip

MAX_SUMMARY_LINES = 15
MAX_SUMMARY_CHARS = 1500
MAX_WARNING_LINES = 4
PAGE_SIZE = 50
WARNING_CHARS = 160


def format_error(info: ErrorInfo) -> str:
    line = f" (line {info.details['line']})" if "line" in info.details else ""
    return f"error {info.code}: {info.message.rstrip('.')}{line}. Hint: {info.hint or 'none'}"


def fmt_day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d")


def fmt_pct(value: float | None, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%" if signed else f"{value:.2f}%"


def fmt_num(value: float | None, digits: int = 2) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def fit_summary(lines: Sequence[str]) -> str:
    """Keep at most MAX_SUMMARY_LINES lines and MAX_SUMMARY_CHARS characters.

    The longest lines are shortened first, and a trailing "Hint: ..." is always kept, so a long
    error message never hides the hint that says how to fix it.
    """
    kept = [_shorten_keep_hint(line, MAX_SUMMARY_CHARS) for line in lines[:MAX_SUMMARY_LINES]]
    while len("\n".join(kept)) > MAX_SUMMARY_CHARS:
        longest = max(range(len(kept)), key=lambda i: len(kept[i]))
        excess = len("\n".join(kept)) - MAX_SUMMARY_CHARS
        target = max(40, len(kept[longest]) - excess)
        if target >= len(kept[longest]):
            kept = kept[:-1]
            continue
        kept[longest] = _shorten_keep_hint(kept[longest], target)
    return "\n".join(kept)


def _shorten_keep_hint(line: str, limit: int) -> str:
    if len(line) <= limit:
        return line
    head, sep, hint = line.partition(" Hint: ")
    tail = f"{sep}{hint}" if sep else ""
    if len(tail) > limit // 2:
        tail = tail[: limit // 2 - 3] + "..."
    room = max(0, limit - len(tail) - 3)
    return head[:room].rstrip() + "..." + tail


def _warning_lines(warnings: Sequence[str]) -> list[str]:
    if not warnings:
        return []
    shown = [w[:WARNING_CHARS] for w in warnings[:MAX_WARNING_LINES]]
    lines = ["warnings:", *(f"- {w}" for w in shown)]
    hidden = len(warnings) - len(shown)
    if hidden > 0:
        lines.append(f"- {hidden} more")
    return lines


def _metric_lines(metrics: Metrics, quote: str) -> list[str]:
    return [
        f"total return {fmt_pct(metrics.total_return_pct, signed=True)} "
        f"(buy and hold {fmt_pct(metrics.buy_and_hold_return_pct, signed=True)}); "
        f"final equity {fmt_num(metrics.final_equity)} {quote}",
        f"annual return {fmt_pct(metrics.annual_return_pct, signed=True)}; "
        f"max drawdown {fmt_pct(metrics.max_drawdown_pct)}",
        f"Sharpe {fmt_num(metrics.sharpe)}, Sortino {fmt_num(metrics.sortino)}, "
        f"Calmar {fmt_num(metrics.calmar)}",
        f"round trips {metrics.trades_all.trades}, win rate "
        f"{fmt_pct(metrics.trades_all.win_rate_pct)}, profit factor "
        f"{fmt_num(metrics.trades_all.profit_factor)}",
        significance_line(metrics),
        f"fees {fmt_num(metrics.fees_paid, 4)} {quote}; net profit "
        f"{fmt_num(metrics.net_profit)} {quote}",
    ]


def significance_line(metrics: Metrics) -> str:
    dsr = "n/a" if metrics.deflated_sharpe is None else f"{metrics.deflated_sharpe * 100:.0f}%"
    attempts = (
        ""
        if metrics.attempts is None
        else f" ({metrics.attempts} attempt{'' if metrics.attempts == 1 else 's'})"
    )
    low, high = metrics.return_ci_low_pct, metrics.return_ci_high_pct
    interval = "n/a" if low is None or high is None else f"{low:+.1f}%..{high:+.1f}%"
    return (
        f"deflated Sharpe {dsr}{attempts}; t {fmt_num(metrics.t_stat, 1)}; 95% interval {interval}"
    )


def futures_text(record: RunRecord) -> str:
    req = record.request
    if req.market != "futures":
        return f"run {record.run_id} is a spot run: no futures positions"
    data = run_futures_report(record)
    lines = [
        f"run {record.run_id} futures: {req.symbol} {req.leverage}x {req.margin_mode.lower()}, "
        f"{req.position_mode.lower()}, trigger {req.trigger_price_type}",
    ]
    positions: list[dict[str, Any]] = data["positions"]
    if not positions:
        lines.append("no open position at the end")
    for pos in positions:
        lines.append(
            f"open {pos['side']} {pos['size']} at {pos['entry']}, mark {pos['mark']}, "
            f"unrealised {pos['unrealised']}, liquidation {pos['liquidation_price']}, "
            f"margin ratio {pos['margin_ratio']}"
        )
    liquidations: list[dict[str, Any]] = data["liquidations"]
    lines.append(f"{len(liquidations)} liquidation(s)")
    if record.metrics is not None:
        m = record.metrics
        lines.append(
            f"funding paid {m.funding_paid:.2f}, received {m.funding_received:.2f}; "
            f"max leverage used {m.max_leverage_used:.2f}x"
        )
    return fit_summary(lines)


def backtest_summary(record: RunRecord) -> str:
    req = record.request
    lines = [
        f"run {record.run_id}: {record.status}",
        f"{req.symbol} {req.timeframe}, {fmt_day(req.start)} to {fmt_day(req.end)}, "
        f"{record.bars} bars" + (" (end shortened by the holdout)" if _clipped(record) else ""),
    ]
    if req.market == "futures":
        lines.append(
            f"futures {req.leverage}x {req.margin_mode.lower()}, {req.position_mode.lower()}"
        )
    if record.metrics is not None:
        lines.extend(_metric_lines(record.metrics, record.quote_asset))
    if record.error is not None:
        lines.append(format_error(record.error))
    lines.extend(_warning_lines(record.warnings))
    return fit_summary(lines)


def run_status_line(record: RunRecord) -> str:
    return f"run {record.run_id}: {record.status}"


def validation_ok(bars: int, warmup: int, intents: int, params: dict[str, object]) -> str:
    return fit_summary(
        [
            f"ok: {bars} candles run, warm-up {warmup}, {intents} intent(s)",
            f"params: {params}",
        ]
    )


def validation_rejected(rejected: Sequence[ErrorInfo]) -> list[str]:
    return [f"rejected: {info.code}: {info.message}" for info in rejected]


def dataset_lines(datasets: Sequence[DatasetInfo]) -> str:
    if not datasets:
        return "no stored data yet; call download_data"
    lines = [
        f"{d.exchange} {d.symbol} {d.timeframe} {fmt_day(d.start)} to {fmt_day(d.end)}: "
        f"{d.candles} candles, {d.gaps} gap(s)"
        for d in datasets[:MAX_SUMMARY_LINES]
    ]
    return fit_summary(lines)


def download_summary(
    symbol: str,
    timeframe: str,
    downloaded: int,
    already: int,
    gaps: Sequence[tuple[int, int]],
    warnings: Sequence[str],
) -> str:
    gap_text = "none" if not gaps else f"{len(gaps)} gap(s)"
    lines = [
        f"downloaded {downloaded} candles for {symbol} {timeframe} ({already} already stored)",
        f"gaps: {gap_text}",
        *_warning_lines(warnings),
    ]
    return fit_summary(lines)


def trade_lines(trips: Sequence[RoundTrip], total: int, offset: int) -> str:
    header = f"trades {offset + 1}-{offset + len(trips)} of {total}" if trips else "no trades"
    rows = [
        f"{offset + i + 1}. {trip.direction} {fmt_day(trip.entry_time)} "
        f"{trip.entry_price:.2f} -> {fmt_day(trip.exit_time)} {trip.exit_price:.2f}, "
        f"pnl {trip.pnl:+.2f} ({trip.return_pct:+.2f}%)"
        for i, trip in enumerate(trips)
    ]
    more = offset + len(trips) < total
    footer = [f"use offset={offset + PAGE_SIZE} for more"] if more else []
    return "\n".join([header, *rows, *footer])


def log_lines(logs: Sequence[str], total: int, offset: int) -> str:
    header = f"logs {offset + 1}-{offset + len(logs)} of {total}" if logs else "no logs"
    return "\n".join([header, *logs])


LIST_LINE_CHARS = 120
STRATEGY_LABEL_CHARS = 24
COMPARE_MAX_LINES = 30
COMPARE_MAX_CHARS = 2500
COMPARE_CELL_CHARS = 14
COMPARE_LABELS = (
    "strategy",
    "symbol",
    "timeframe",
    "from",
    "to",
    "total return",
    "buy and hold",
    "annual return",
    "max drawdown",
    "Sharpe",
    "Sortino",
    "Calmar",
    "round trips",
    "win rate",
    "profit factor",
    "net profit",
    "deflated Sharpe",
    "attempts",
)


def iso_time(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def strategy_label(strategy: str | None, version: int | None) -> str:
    if strategy is None:
        return "raw code"
    return strategy if version is None else f"{strategy}@{version}"


def _pct_one(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}%"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def period_text(start: int, end: int) -> str:
    return f"{fmt_day(start)}..{fmt_day(end)}"


def run_list_line(row: RunRow) -> str:
    label = _clip(strategy_label(row.strategy, row.strategy_version), STRATEGY_LABEL_CHARS)
    trips = "n/a" if row.round_trips is None else str(row.round_trips)
    line = (
        f"{row.run_id} {row.status} {label} {row.symbol} {row.timeframe} "
        f"{period_text(row.start, row.end)} ret {_pct_one(row.total_return_pct)} "
        f"(bh {_pct_one(row.buy_and_hold_return_pct)}) dd {_pct_one(row.max_drawdown_pct)} "
        f"sharpe {fmt_num(row.sharpe)} trips {trips}"
    )
    return _clip(line, LIST_LINE_CHARS)


def run_list_text(rows: Sequence[RunRow], total: int, offset: int) -> str:
    if total == 0:
        return "no runs match"
    if not rows:
        return f"no runs at offset {offset}; {total} match"
    end = offset + len(rows)
    footer = f"runs {offset + 1}-{end} of {total}"
    if end < total:
        footer += f"; use offset={end} for more"
    return "\n".join([*(run_list_line(row) for row in rows), footer])


def save_strategy_text(
    name: str, version: int, created: bool, params: Mapping[str, object], warmup: int
) -> str:
    if not created:
        return f"unchanged: {name}@{version} has the same code"
    return fit_summary([f"saved {name}@{version} (params: {dict(params)}, warm-up {warmup})"])


def request_text(record: RunRecord, include_code: bool) -> str:
    req = record.request
    max_volume = "none" if req.max_volume_pct is None else str(req.max_volume_pct)
    lines = [
        f"run {record.run_id}: {record.status}",
        f"strategy: {strategy_label(req.strategy, req.strategy_version)}; "
        f"code hash {code_hash(req.code)[:12]}",
        f"symbol {req.symbol}, timeframe {req.timeframe}",
        f"start {iso_time(req.start)}, end {iso_time(req.end)}",
        f"params: {json.dumps(dict(req.params), sort_keys=True, default=str)}",
        f"initial_quote {req.initial_quote}, slippage_bps {req.slippage_bps}, "
        f"max_volume_pct {max_volume}, bar_magnifier {req.bar_magnifier}, seed {req.seed}",
    ]
    if include_code:
        lines.extend(["code:", req.code])
    elif req.strategy is None:
        lines.append("raw code is not shown; pass include_code=true to get it")
    return "\n".join(lines)


def _compare_cells(record: RunRecord) -> list[str]:
    req = record.request
    head = [
        _clip(strategy_label(req.strategy, req.strategy_version), COMPARE_CELL_CHARS),
        req.symbol,
        req.timeframe,
        fmt_day(req.start),
        fmt_day(req.end),
    ]
    m = record.metrics
    if m is None:
        return [*head, *(["n/a"] * (len(COMPARE_LABELS) - len(head)))]
    trades = m.trades_all
    drawdown = None if m.max_drawdown_pct is None else -abs(m.max_drawdown_pct)
    return [
        *head,
        fmt_pct(m.total_return_pct, signed=True),
        fmt_pct(m.buy_and_hold_return_pct, signed=True),
        fmt_pct(m.annual_return_pct, signed=True),
        fmt_pct(drawdown),
        fmt_num(m.sharpe),
        fmt_num(m.sortino),
        fmt_num(m.calmar),
        str(trades.trades),
        fmt_pct(trades.win_rate_pct),
        fmt_num(trades.profit_factor),
        fmt_num(m.net_profit),
        "n/a" if m.deflated_sharpe is None else fmt_pct(m.deflated_sharpe * 100),
        "n/a" if m.attempts is None else str(m.attempts),
    ]


def compare_text(
    records: Sequence[RunRecord],
    differences: Sequence[str],
    best: str | None,
) -> str:
    headers = [record.run_id for record in records]
    cells = [_compare_cells(record) for record in records]
    label_width = max(len(label) for label in COMPARE_LABELS)
    widths = [
        max(len(headers[i]), *(len(cells[i][row]) for row in range(len(COMPARE_LABELS))))
        for i in range(len(records))
    ]
    lines = [
        "  ".join([" " * label_width, *(h.ljust(w) for h, w in zip(headers, widths, strict=True))])
    ]
    for row, label in enumerate(COMPARE_LABELS):
        values = [cells[i][row].ljust(widths[i]) for i in range(len(records))]
        lines.append("  ".join([label.ljust(label_width), *values]).rstrip())
    lines.append("differences: " + (", ".join(differences) if differences else "none"))
    lines.append(f"best by sharpe: {best if best is not None else 'none'}")
    return _fit_compare(lines)


def holdout_text(check: HoldoutCheck) -> str:
    src = check.source
    look = check.holdout
    step = TIMEFRAME_MS[src.request.timeframe]
    last = look.request.end - step
    lines = [
        f"holdout {src.run_id} on {src.request.symbol} {src.request.timeframe}: "
        f"{fmt_day(check.cutoff)} to {fmt_day(last)}, {look.bars} candles; look run {look.run_id}",
        f"{'':<14}{'in-sample':>12}{'holdout':>12}",
        _row("total return", src.metrics, look.metrics, "total_return_pct", "signed"),
        _row("buy and hold", src.metrics, look.metrics, "buy_and_hold_return_pct", "signed"),
        _row("max drawdown", src.metrics, look.metrics, "max_drawdown_pct", "drawdown"),
        _row("Sharpe", src.metrics, look.metrics, "sharpe", "number"),
        _row("round trips", src.metrics, look.metrics, "round trips", "trips"),
        _row("win rate", src.metrics, look.metrics, "win rate", "win"),
        f"look {check.looks} on this holdout",
        *_warning_lines(check.warnings),
    ]
    return fit_summary(lines)


def _row(
    label: str,
    left: Metrics | None,
    right: Metrics | None,
    attribute: str,
    kind: str,
) -> str:
    return f"{label:<14}{_cell(left, attribute, kind):>12}{_cell(right, attribute, kind):>12}"


def _cell(metrics: Metrics | None, attribute: str, kind: str) -> str:
    if metrics is None:
        return "n/a"
    if kind == "trips":
        return str(metrics.trades_all.trades)
    if kind == "win":
        return fmt_pct(metrics.trades_all.win_rate_pct)
    value = getattr(metrics, attribute)
    if kind == "number":
        return fmt_num(value)
    if kind == "drawdown":
        return fmt_pct(None if value is None else -abs(value))
    return fmt_pct(value, signed=True)


def _trips(metrics: Metrics | None) -> str:
    return "n/a" if metrics is None else str(metrics.trades_all.trades)


def _win_rate(metrics: Metrics | None) -> str:
    return "n/a" if metrics is None else fmt_pct(metrics.trades_all.win_rate_pct)


def _fit_compare(lines: list[str]) -> str:
    kept: list[str] = []
    size = 0
    for line in lines:
        if len(kept) + 1 > COMPARE_MAX_LINES or size + len(line) + 1 > COMPARE_MAX_CHARS:
            kept.append("output cut; compare fewer runs")
            break
        kept.append(line)
        size += len(line) + 1
    return "\n".join(kept)


def _clipped(record: RunRecord) -> bool:
    return any(w.startswith("end clipped to ") for w in record.warnings)
