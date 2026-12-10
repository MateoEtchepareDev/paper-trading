"""The ten MCP tools (U1 to U9) over the application use cases."""

import functools
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from typing import Any, Protocol

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

from papertrading.adapters.inbound.mcp import futures_tools as live_futures
from papertrading.adapters.inbound.mcp.formatters import (
    PAGE_SIZE,
    backtest_summary,
    compare_text,
    download_summary,
    fmt_day,
    fmt_num,
    fmt_pct,
    format_error,
    futures_text,
    holdout_text,
    log_lines,
    request_text,
    run_list_text,
    run_status_line,
    save_strategy_text,
    strategy_label,
    trade_lines,
    validation_ok,
    validation_rejected,
)
from papertrading.application.futures_backtest import run_futures_report
from papertrading.application.futures_matching import FuturesLive
from papertrading.application.futures_settings import (
    FuturesDefaults,
    FuturesSettingsService,
    resolve_futures,
)
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import RunQuery
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import (
    BacktestRequest,
    CompareRuns,
    ListRuns,
    RunRecord,
    RunRegistry,
    code_hash,
    finite_decimal,
    invalid_request,
    run_not_found,
)
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.application.times import parse_time
from papertrading.application.validate_holdout import ValidateOnHoldout
from papertrading.domain.errors import DomainError, ErrorInfo, shape_error
from papertrading.domain.market.calendar import ASSET_CLASSES

DETAILS = ("summary", "metrics", "trades", "logs", "request")


def _wall_clock() -> int:
    return int(time.time() * 1000)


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
        "details": {str(key): str(value) for key, value in info.details.items()},
    }


def _run_dict(record: RunRecord) -> dict[str, Any]:
    req = record.request
    data: dict[str, Any] = {
        "run_id": record.run_id,
        "status": str(record.status),
        "strategy": strategy_label(req.strategy, req.strategy_version),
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
            "deflated_sharpe": m.deflated_sharpe,
            "attempts": m.attempts,
            "psr": m.psr,
            "t_stat": m.t_stat,
            "return_ci_low_pct": m.return_ci_low_pct,
            "return_ci_high_pct": m.return_ci_high_pct,
            "ambiguous_candles": m.ambiguous_candles,
            "magnifier_resolved": m.magnifier_resolved,
            "magnifier_missing": m.magnifier_missing,
            "magnifier_still_ambiguous": m.magnifier_still_ambiguous,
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


def _compare_dict(record: RunRecord) -> dict[str, Any]:
    m = record.metrics
    return {
        "run_id": record.run_id,
        "status": str(record.status),
        "strategy": strategy_label(record.request.strategy, record.request.strategy_version),
        "total_return_pct": None if m is None else m.total_return_pct,
        "buy_and_hold_return_pct": None if m is None else m.buy_and_hold_return_pct,
        "max_drawdown_pct": None
        if m is None or m.max_drawdown_pct is None
        else -abs(m.max_drawdown_pct),
        "sharpe": None if m is None else m.sharpe,
        "round_trips": None if m is None else m.trades_all.trades,
        "deflated_sharpe": None if m is None else m.deflated_sharpe,
        "attempts": None if m is None else m.attempts,
    }


class PositionSource(Protocol):
    """The spot paper positions the merged get_positions tool reads (TradingTools)."""

    async def spot_positions(self, symbol: str | None = None) -> CallToolResult: ...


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
        strategies: StrategyService,
        guard: GuardService | None = None,
        futures: FuturesSettingsService | None = None,
        live_futures: FuturesLive | None = None,
        positions: PositionSource | None = None,
    ) -> None:
        self._live_futures = live_futures
        self._positions = positions
        self._guide = guide
        self._market = market
        self._validate = validate
        self._backtests = backtests
        self._registry = registry
        self._jobs = jobs
        self._max_wait_s = max_wait_s
        self._strategies = strategies
        self._futures = futures
        self._list_runs = ListRuns(registry)
        self._compare = CompareRuns(registry)
        self._guard = guard if guard is not None else GuardService(None, market, _wall_clock)
        self._holdout = ValidateOnHoldout(market, backtests, registry, self._guard)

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
            self.list_symbols,
            name="list_symbols",
            description="Symbols by venue and asset class: crypto (Binance), or stock, etf and "
            "index (Yahoo, read-only for live trading). Pass asset_class to filter.",
        )
        server.add_tool(
            self.get_candles,
            name="get_candles",
            description="Stored candles of a symbol for a timeframe and period: the count and "
            "the last 20.",
        )
        server.add_tool(
            self.download_data,
            name="download_data",
            description="Download and store candles for a symbol (Binance crypto or Yahoo stocks, "
            "ETFs by ticker), timeframe and period. Start and end are ISO dates or milliseconds.",
        )
        server.add_tool(
            self.validate_strategy,
            name="validate_strategy",
            description="Check that a strategy loads and runs on the last 300 stored candles. "
            "Saves nothing. Reports errors with line and hint.",
        )
        server.add_tool(
            self.save_strategy,
            name="save_strategy",
            description="Save a named strategy version after checking that it loads. Saving the "
            "same code again changes nothing. Use the name in run_backtest.",
        )
        server.add_tool(
            self.run_backtest,
            name="run_backtest",
            description="Run a strategy over a period of stored candles and return the summary "
            "with metrics. Give code, or strategy=name (latest) or name@version. Downloads "
            "missing candles first. market=margin (F28) runs a spot margin account: borrows "
            "automatically, hourly interest, liquidation at the candle low; needs leverage 3, 5 or "
            "10 and a USDT pair, candles under 1h.",
        )
        server.add_tool(
            self.set_futures_mode,
            name="set_futures_mode",
            description="Save a symbol's futures settings: leverage (1 to the bracket limit), "
            "margin_mode ISOLATED or CROSS, position_mode ONE_WAY or HEDGE, trigger_price_type "
            "LAST or MARK. Futures backtests that leave them out use these.",
        )
        server.add_tool(
            self.get_positions,
            name="get_positions",
            description="Give exactly one of: run_id (a backtest's futures positions, settings "
            "and funding) or market (spot: each asset held with value and P&L; futures: open "
            "live positions). symbol filters the rows.",
        )
        server.add_tool(
            self.get_run,
            name="get_run",
            description="Get a run by id. detail: summary, metrics, trades, logs or request "
            "(arguments to repeat the run). Trades and logs are paginated by offset (50 per "
            "page); include_code=true adds the code.",
        )
        server.add_tool(
            self.list_runs,
            name="list_runs",
            description="Find saved runs. Filters: symbol, timeframe, strategy, status, "
            "min_round_trips. sort: created, total_return, sharpe, sortino, calmar, "
            "max_drawdown, profit_factor, win_rate, round_trips or deflated_sharpe. "
            "Pages of up to 100.",
        )
        server.add_tool(
            self.compare_runs,
            name="compare_runs",
            description="Compare 2 to 10 runs by id: metrics side by side and what differs.",
        )
        server.add_tool(
            self.validate_on_holdout,
            name="validate_on_holdout",
            description="Run a done backtest's exact code and settings on the hidden holdout "
            "data and show it next to the in-sample result. Each call counts as a look.",
        )

    async def get_guide(self, include_examples: bool = False) -> CallToolResult:
        result = self._guide.execute()
        header = (
            f"timeframes: {', '.join(result.timeframes)}\n"
            f"stored symbols: {', '.join(result.symbols) or 'none yet'}\n"
            f"{result.holdout}\n"
            "Agents: get_briefing(symbols, timeframe, account, detail, max_tokens) reads the "
            "market (trend, momentum, book, levels, account) in one compact text."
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

    async def list_symbols(self, asset_class: str | None = None) -> CallToolResult:
        """Symbols of every venue, optionally of one asset class."""
        with tool_errors():
            if asset_class is not None and asset_class not in ASSET_CLASSES:
                raise shape_error(
                    "asset_class", f"asset_class must be one of {', '.join(ASSET_CLASSES)}"
                )
            infos = await self._market.list_symbols(asset_class)
        rows = [
            {"symbol": info.symbol, "venue": info.venue, "asset_class": info.asset_class}
            for info in infos
        ]
        lines = [f"{r['symbol']} {r['asset_class']} ({r['venue']})" for r in rows]
        return _text("\n".join(lines) or "no symbols", {"symbols": rows})

    @reports_failures
    async def get_candles(
        self, symbol: str, timeframe: str, start: str | int, end: str | int
    ) -> CallToolResult:
        """The stored candles of a symbol in a period: the count and the last 20, to stay short."""
        with tool_errors():
            first = parse_time(start, "start")
            last = parse_time(end, "end")
            await self._market.symbol_info(symbol)
            candles = self._market.read_stored(symbol, timeframe, first, last)
        shown = candles[-20:]
        lines = [f"{symbol} {timeframe}: {len(candles)} stored candle(s), last {len(shown)}:"]
        lines += [f"{c.t} o={c.o} h={c.h} l={c.l} c={c.c} v={c.v}" for c in shown]
        rows = [
            {"time": c.t, "open": c.o, "high": c.h, "low": c.l, "close": c.c, "volume": c.v}
            for c in shown
        ]
        return _text("\n".join(lines), {"count": len(candles), "candles": rows})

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
        if result.note is not None:
            lines.append(result.note)
        return _text("\n".join(lines), structured)

    @reports_failures
    async def save_strategy(self, name: str, code: str, note: str | None = None) -> CallToolResult:
        with tool_errors():
            result = await self._strategies.save(name, code, note)
        text = save_strategy_text(
            result.name, result.version, result.created, result.params, result.warmup
        )
        structured: dict[str, Any] = {
            "name": result.name,
            "version": result.version,
            "created": result.created,
            "params": dict(result.params),
            "warmup": result.warmup,
        }
        return _text(text, structured)

    @reports_failures
    async def run_backtest(
        self,
        symbol: str,
        timeframe: str,
        start: str | int,
        end: str | int,
        code: str | None = None,
        strategy: str | None = None,
        params: dict[str, Any] | None = None,
        initial_quote: float = 10000.0,
        seed: int = 0,
        bar_magnifier: bool = False,
        market: str = "spot",
        leverage: int | None = None,
        margin_mode: str | None = None,
        position_mode: str | None = None,
        trigger_price_type: str | None = None,
    ) -> CallToolResult:
        with tool_errors():
            if (code is None) == (strategy is None):
                raise invalid_request(
                    "code", "give exactly one of code, or strategy='name' or 'name@version'"
                )
            run_code = code or ""
            strategy_name: str | None = None
            strategy_version: int | None = None
            if strategy is not None:
                resolved = await self._strategies.resolve(strategy)
                run_code = resolved.code
                strategy_name, strategy_version = resolved.name, resolved.version
            futures = self._futures_defaults(
                symbol, market, leverage, margin_mode, position_mode, trigger_price_type
            )
            request = BacktestRequest(
                code=run_code,
                symbol=symbol,
                timeframe=timeframe,
                start=parse_time(start, "start"),
                end=parse_time(end, "end"),
                params=params or {},
                initial_quote=finite_decimal("initial_quote", initial_quote),
                bar_magnifier=bar_magnifier,
                seed=seed,
                strategy=strategy_name,
                strategy_version=strategy_version,
                market=market,
                leverage=futures.leverage,
                margin_mode=futures.margin_mode,
                position_mode=futures.position_mode,
                trigger_price_type=futures.trigger_price_type,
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

    def _futures_defaults(
        self,
        symbol: str,
        market: str,
        leverage: int | None,
        margin_mode: str | None,
        position_mode: str | None,
        trigger_price_type: str | None,
    ) -> FuturesDefaults:
        """The call's futures fields, with the saved settings of the symbol for those left out."""
        return resolve_futures(
            self._futures, symbol, market, leverage, margin_mode, position_mode, trigger_price_type
        )

    def _futures_service(self) -> FuturesSettingsService:
        if self._futures is None:
            raise DomainError(
                ErrorInfo(
                    code="futures_unavailable",
                    message="Futures settings are not configured.",
                    hint="start the app with its database",
                )
            )
        return self._futures

    @reports_failures
    async def set_futures_mode(
        self,
        symbol: str,
        leverage: int,
        margin_mode: str = "ISOLATED",
        position_mode: str = "ONE_WAY",
        trigger_price_type: str | None = None,
        live: bool = False,
    ) -> CallToolResult:
        with tool_errors():
            if live:
                text = live_futures.set_live_mode(
                    live_futures.service(self._live_futures),
                    symbol.upper(),
                    leverage,
                    margin_mode,
                    position_mode,
                    trigger_price_type,
                )
                return _text(text, {"symbol": symbol.upper(), "leverage": leverage})
            saved = self._futures_service().save(
                symbol, leverage, margin_mode, position_mode, trigger_price_type or "LAST"
            )
        text = (
            f"{symbol} futures: {saved.leverage}x {saved.margin_mode.lower()}, "
            f"{saved.position_mode.lower()}, trigger {saved.trigger_price_type}; "
            "futures backtests that leave these out use them"
        )
        return _text(text, saved.as_dict())

    @reports_failures
    async def get_positions(
        self,
        run_id: str | None = None,
        market: str | None = None,
        symbol: str | None = None,
    ) -> CallToolResult:
        with tool_errors():
            if (run_id is None) == (market is None):
                raise shape_error("market", "give exactly one of run_id or market")
            if run_id is not None:
                record = await self._registry.find(run_id)
                if record is None:
                    raise run_not_found(run_id)
                return _text(futures_text(record), run_futures_report(record))
            if live_futures.check_market(market or "") == "futures":
                text = live_futures.positions_text(
                    live_futures.service(self._live_futures), symbol and symbol.upper()
                )
                return _text(text, {"market": "futures"})
            if self._positions is None:
                raise shape_error("market", "live paper positions are not available")
            return await self._positions.spot_positions(symbol and symbol.upper())

    @reports_failures
    async def get_run(
        self,
        run_id: str,
        detail: str = "summary",
        offset: int = 0,
        include_code: bool = False,
    ) -> CallToolResult:
        with tool_errors():
            record = await self._registry.find(run_id)
        if record is None:
            raise ToolFailure(run_not_found(run_id).info)
        if detail not in DETAILS:
            raise ToolFailure(
                ErrorInfo(
                    code="invalid_request",
                    message="Invalid 'detail'.",
                    hint=f"detail must be one of {', '.join(DETAILS)}",
                )
            )
        if detail == "request":
            return self._request(record, include_code)
        if detail == "metrics":
            structured = record.metrics.to_dict() if record.metrics is not None else None
            return _text(_metric_text(record), {"run_id": run_id, "metrics": structured})
        if detail == "trades":
            return self._trades(record, max(offset, 0))
        if detail == "logs":
            return self._logs(record, max(offset, 0))
        return _text(backtest_summary(record), _run_dict(record))

    @reports_failures
    async def list_runs(
        self,
        symbol: str | None = None,
        timeframe: str | None = None,
        strategy: str | None = None,
        status: str | None = None,
        min_round_trips: int | None = None,
        sweep_id: str | None = None,
        sort: str = "created",
        descending: bool = True,
        limit: int = 20,
        offset: int = 0,
    ) -> CallToolResult:
        query = RunQuery(
            symbol=symbol,
            timeframe=timeframe,
            strategy=strategy,
            status=status,
            min_round_trips=min_round_trips,
            sweep_id=sweep_id,
            sort=sort,
            descending=descending,
            limit=limit,
            offset=max(offset, 0),
        )
        with tool_errors():
            rows, total = await self._list_runs.execute(query)
        structured: dict[str, Any] = {
            "total": total,
            "offset": query.offset,
            "limit": query.limit,
            "runs": [asdict(row) for row in rows],
        }
        return _text(run_list_text(rows, total, query.offset), structured)

    @reports_failures
    async def compare_runs(self, run_ids: list[str]) -> CallToolResult:
        with tool_errors():
            comparison = await self._compare.execute(run_ids)
        text = compare_text(comparison.records, comparison.differences, comparison.best_by_sharpe)
        structured: dict[str, Any] = {
            "runs": [_compare_dict(record) for record in comparison.records],
            "differences": comparison.differences,
            "best_by_sharpe": comparison.best_by_sharpe,
        }
        return _text(text, structured)

    @reports_failures
    async def validate_on_holdout(self, run_id: str) -> CallToolResult:
        with tool_errors():
            check = await self._holdout.execute(run_id)
        structured: dict[str, Any] = {
            "run_id": check.source.run_id,
            "holdout_run_id": check.holdout.run_id,
            "cutoff": check.cutoff,
            "looks": check.looks,
            "in_sample": _run_dict(check.source)["metrics"],
            "holdout": _run_dict(check.holdout)["metrics"],
            "warnings": check.warnings,
        }
        return _text(holdout_text(check), structured)

    def _request(self, record: RunRecord, include_code: bool) -> CallToolResult:
        req = record.request
        structured: dict[str, Any] = {
            "run_id": record.run_id,
            "strategy": req.strategy,
            "strategy_version": req.strategy_version,
            "code_hash": code_hash(req.code),
            "symbol": req.symbol,
            "timeframe": req.timeframe,
            "start": req.start,
            "end": req.end,
            "params": dict(req.params),
            "initial_quote": str(req.initial_quote),
            "slippage_bps": str(req.slippage_bps),
            "max_volume_pct": None if req.max_volume_pct is None else str(req.max_volume_pct),
            "bar_magnifier": req.bar_magnifier,
            "market": req.market,
            "leverage": req.leverage,
            "margin_mode": req.margin_mode,
            "position_mode": req.position_mode,
            "trigger_price_type": req.trigger_price_type,
            "seed": req.seed,
        }
        if include_code:
            structured["code"] = req.code
        return _text(request_text(record, include_code), structured)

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
