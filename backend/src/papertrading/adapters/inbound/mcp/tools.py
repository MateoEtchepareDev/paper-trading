"""The six MCP tools (U1 to U3, U5, U6) over the application use cases."""

import functools
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

from papertrading.adapters.inbound.mcp.formatters import (
    PAGE_SIZE,
    backtest_summary,
    download_summary,
    fmt_day,
    fmt_num,
    fmt_pct,
    format_error,
    log_lines,
    run_status_line,
    trade_lines,
    validation_ok,
    validation_rejected,
)
from papertrading.application.get_guide import GetGuide
from papertrading.application.jobs import JobRunner
from papertrading.application.market_data import MarketDataService
from papertrading.application.run_backtest import RunBacktest, invalid_request
from papertrading.application.runs import BacktestRequest, RunRecord, RunRegistry
from papertrading.application.strategies import ValidateStrategy
from papertrading.domain.errors import DomainError, ErrorInfo

DETAILS = ("summary", "metrics", "trades", "logs")


class ToolFailure(Exception):
    def __init__(self, info: ErrorInfo) -> None:
        super().__init__(info.message)
        self.info = info


@contextmanager
def tool_errors() -> Iterator[None]:
    try:
        yield
    except DomainError as exc:
        raise ToolFailure(exc.info) from exc


def _failure(info: ErrorInfo) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=format_error(info))],
        structuredContent={"error": _error_dict(info)},
        isError=True,
    )


def reports_failures(
    func: Callable[..., Awaitable[CallToolResult]],
) -> Callable[..., Awaitable[CallToolResult]]:
    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> CallToolResult:
        try:
            return await func(*args, **kwargs)
        except ToolFailure as failure:
            return _failure(failure.info)

    return wrapper


def parse_time(value: str | int, name: str) -> int:
    """Milliseconds since the epoch, from an int or a string of digits or an ISO date (UTC)."""
    if isinstance(value, int):
        return value
    text = value.strip()
    if text.isdigit():
        return int(text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise invalid_request(
            name, "use an ISO date such as 2026-01-31 or milliseconds since the epoch"
        ) from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)


def _text(text: str, structured: dict[str, Any] | None = None) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structuredContent=structured,
    )


def _error_dict(info: ErrorInfo | None) -> dict[str, Any] | None:
    if info is None:
        return None
    return {
        "code": info.code,
        "message": info.message,
        "hint": info.hint,
        "line": info.details.get("line"),
    }


def _run_dict(record: RunRecord) -> dict[str, Any]:
    req = record.request
    data: dict[str, Any] = {
        "run_id": record.run_id,
        "status": str(record.status),
        "symbol": req.symbol,
        "timeframe": req.timeframe,
        "start": req.start,
        "end": req.end,
        "bars": record.bars,
        "quote_asset": record.quote_asset,
        "fingerprint": record.fingerprint,
        "warnings": list(record.warnings),
        "error": _error_dict(record.error),
        "metrics": None,
    }
    if record.metrics is not None:
        m = record.metrics
        data["metrics"] = {
            "total_return_pct": m.total_return_pct,
            "buy_and_hold_return_pct": m.buy_and_hold_return_pct,
            "annual_return_pct": m.annual_return_pct,
            "max_drawdown_pct": m.max_drawdown_pct,
            "sharpe": m.sharpe,
            "sortino": m.sortino,
            "calmar": m.calmar,
            "round_trips": m.trades_all.trades,
            "win_rate_pct": m.trades_all.win_rate_pct,
            "profit_factor": m.trades_all.profit_factor,
            "fees_paid": m.fees_paid,
            "net_profit": m.net_profit,
            "final_equity": m.final_equity,
        }
    return data


def _metric_text(record: RunRecord) -> str:
    if record.metrics is None:
        return f"run {record.run_id}: {record.status}, no metrics yet"
    m = record.metrics
    quote = record.quote_asset
    lines = [
        f"run {record.run_id}: {record.status}",
        f"total return {fmt_pct(m.total_return_pct)} (buy and hold "
        f"{fmt_pct(m.buy_and_hold_return_pct)}); final equity {fmt_num(m.final_equity)} {quote}",
        f"annual return {fmt_pct(m.annual_return_pct)}; volatility "
        f"{fmt_pct(m.annual_volatility_pct)}; max drawdown {fmt_pct(m.max_drawdown_pct)}",
        f"Sharpe {fmt_num(m.sharpe)}, Sortino {fmt_num(m.sortino)}, Calmar {fmt_num(m.calmar)}",
        f"all trades: {m.trades_all.trades}, win rate {fmt_pct(m.trades_all.win_rate_pct)}, "
        f"profit factor {fmt_num(m.trades_all.profit_factor)}, "
        f"worst losing streak {m.trades_all.worst_losing_streak}",
        f"long {m.trades_long.trades} trades, short {m.trades_short.trades} trades; "
        f"time in market {fmt_pct(m.time_in_market_pct)}",
        f"max position {fmt_num(m.max_position_qty, 6)} base, worth "
        f"{fmt_num(m.max_position_value)} {quote} at the fill price",
        f"fees {fmt_num(m.fees_paid, 4)} {quote}; net profit {fmt_num(m.net_profit)} {quote}",
    ]
    return "\n".join(lines)


class BacktestTools:
    def __init__(
        self,
        guide: GetGuide,
        market: MarketDataService,
        validate: ValidateStrategy,
        backtests: RunBacktest,
        registry: RunRegistry,
        jobs: JobRunner,
        max_wait_s: float,
    ) -> None:
        self._guide = guide
        self._market = market
        self._validate = validate
        self._backtests = backtests
        self._registry = registry
        self._jobs = jobs
        self._max_wait_s = max_wait_s

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.get_guide,
            name="get_guide",
            description="Strategy format, context fields, order rules and examples. Read first.",
        )
        server.add_tool(
            self.list_data,
            name="list_data",
            description="Stored candle datasets: exchange, symbol, timeframe, range, gaps.",
        )
        server.add_tool(
            self.download_data,
            name="download_data",
            description="Download and store candles from Binance for a symbol, timeframe and "
            "period. Start and end are ISO dates or milliseconds.",
        )
        server.add_tool(
            self.validate_strategy,
            name="validate_strategy",
            description="Check that a strategy loads and runs on the last 300 stored candles. "
            "Saves nothing. Reports errors with line and hint.",
        )
        server.add_tool(
            self.run_backtest,
            name="run_backtest",
            description="Run a strategy over a period of stored candles and return the summary "
            "with metrics. Downloads missing candles first.",
        )
        server.add_tool(
            self.get_run,
            name="get_run",
            description="Get a run by id. detail: summary, metrics, trades or logs. Trades and "
            "logs are paginated by offset (50 per page).",
        )

    async def get_guide(self, include_examples: bool = False) -> CallToolResult:
        result = self._guide.execute()
        header = (
            f"timeframes: {', '.join(result.timeframes)}\n"
            f"stored symbols: {', '.join(result.symbols) or 'none yet'}"
        )
        parts = [header, result.guide]
        if include_examples:
            for name, code in result.examples.items():
                parts.append(f"## example: {name}\n```python\n{code}\n```")
        structured: dict[str, Any] = {
            "timeframes": result.timeframes,
            "symbols": result.symbols,
            "examples": sorted(result.examples) if not include_examples else dict(result.examples),
        }
        return _text("\n\n".join(parts), structured)

    async def list_data(self) -> CallToolResult:
        datasets = self._market.list()
        if not datasets:
            return _text("no stored data yet; call download_data", {"datasets": []})
        lines = [
            f"{d.exchange} {d.symbol} {d.timeframe} {fmt_day(d.start)} to {fmt_day(d.end)}: "
            f"{d.candles} candles, {d.gaps} gap(s)"
            for d in datasets
        ]
        structured = {"datasets": [asdict(d) for d in datasets]}
        return _text("\n".join(lines), structured)

    @reports_failures
    async def download_data(
        self,
        symbol: str,
        timeframe: str,
        start: str | int,
        end: str | int,
    ) -> CallToolResult:
        with tool_errors():
            report = await self._market.download(
                symbol,
                timeframe,
                parse_time(start, "start"),
                parse_time(end, "end"),
            )
        text = download_summary(
            symbol,
            timeframe,
            report.downloaded,
            report.already_stored,
            report.gaps,
            report.warnings,
        )
        structured = {
            "symbol": symbol,
            "timeframe": timeframe,
            "start": report.start,
            "end": report.end,
            "downloaded": report.downloaded,
            "already_stored": report.already_stored,
            "gaps": [list(gap) for gap in report.gaps],
            "warnings": report.warnings,
        }
        return _text(text, structured)

    @reports_failures
    async def validate_strategy(
        self,
        code: str,
        symbol: str,
        timeframe: str,
        params: dict[str, Any] | None = None,
    ) -> CallToolResult:
        with tool_errors():
            result = await self._validate.execute(code, symbol, timeframe, params)
        structured: dict[str, Any] = {
            "ok": result.ok,
            "params": dict(result.params),
            "warmup": result.warmup,
            "bars": result.bars,
            "intents": result.intents,
            "rejected": [_error_dict(info) for info in result.rejected],
            "error": _error_dict(result.error),
        }
        if result.error is not None:
            raise ToolFailure(result.error)
        lines = [validation_ok(result.bars, result.warmup, result.intents, dict(result.params))]
        lines.extend(validation_rejected(result.rejected))
        return _text("\n".join(lines), structured)

    @reports_failures
    async def run_backtest(
        self,
        code: str,
        symbol: str,
        timeframe: str,
        start: str | int,
        end: str | int,
        params: dict[str, Any] | None = None,
        initial_quote: float = 10000.0,
        seed: int = 0,
    ) -> CallToolResult:
        with tool_errors():
            request = BacktestRequest(
                code=code,
                symbol=symbol,
                timeframe=timeframe,
                start=parse_time(start, "start"),
                end=parse_time(end, "end"),
                params=params or {},
                initial_quote=Decimal(str(initial_quote)),
                seed=seed,
            )
            record = await self._backtests.start(request)
        finished = await self._jobs.submit(self._backtests.run(record), self._max_wait_s)
        if not finished:
            text = (
                f"{run_status_line(record)}; still running after {self._max_wait_s:g} s. "
                f"Call get_run with run_id {record.run_id} to check it."
            )
            return _text(text, {"run_id": record.run_id, "status": str(record.status)})
        return _text(backtest_summary(record), _run_dict(record))

    @reports_failures
    async def get_run(
        self,
        run_id: str,
        detail: str = "summary",
        offset: int = 0,
    ) -> CallToolResult:
        record = self._registry.get(run_id)
        if record is None:
            raise ToolFailure(
                ErrorInfo(
                    code="run_not_found",
                    message=f"No run {run_id}.",
                    hint="run ids look like r-1a2b3c4d; start one with run_backtest",
                )
            )
        if detail not in DETAILS:
            raise ToolFailure(
                ErrorInfo(
                    code="invalid_request",
                    message="Invalid 'detail'.",
                    hint=f"detail must be one of {', '.join(DETAILS)}",
                )
            )
        if detail == "metrics":
            structured = record.metrics.to_dict() if record.metrics is not None else None
            return _text(_metric_text(record), {"run_id": run_id, "metrics": structured})
        if detail == "trades":
            return self._trades(record, max(offset, 0))
        if detail == "logs":
            return self._logs(record, max(offset, 0))
        return _text(backtest_summary(record), _run_dict(record))

    def _trades(self, record: RunRecord, offset: int) -> CallToolResult:
        total = len(record.round_trips)
        page = record.round_trips[offset : offset + PAGE_SIZE]
        structured = {
            "run_id": record.run_id,
            "total": total,
            "offset": offset,
            "trades": [asdict(trip) for trip in page],
        }
        return _text(trade_lines(page, total, offset), structured)

    def _logs(self, record: RunRecord, offset: int) -> CallToolResult:
        total = len(record.logs)
        page = record.logs[offset : offset + PAGE_SIZE]
        structured = {"run_id": record.run_id, "total": total, "offset": offset, "logs": page}
        return _text(log_lines(page, total, offset), structured)
