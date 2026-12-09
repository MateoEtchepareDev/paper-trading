"""The live-run tools (F16): start, watch and stop strategies on live prices with virtual money.

Results are short text lines; the structured part carries the same numbers.
"""

from collections.abc import Mapping
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.formatters import iso_time
from papertrading.adapters.inbound.mcp.tools import (
    ToolFailure,
    _text,
    reports_failures,
    tool_errors,
)
from papertrading.application.futures_requests import check_market
from papertrading.application.live_control import LiveControl, RunView, StartRequest, StopResult
from papertrading.application.ports import TIMEFRAME_MS, AccountEventRow
from papertrading.application.supervisor import ChildRequest, Supervisor
from papertrading.domain.agent.limits import strategy_ref
from papertrading.domain.errors import DomainError, fmt_decimal, shape_error
from papertrading.domain.live.risk import RiskStops
from papertrading.domain.models import OrderStatus

_CENT = Decimal("0.01")
_ZERO = Decimal("0")
_LIST_LIMIT = 15
_EVENTS_SHOWN = 5
_FILLS_SHOWN = 5
_ORDERS_SHOWN = 2
_DETAIL_MAX = 100
_HOUR_MS = 3_600_000
_MIN_MS = 60_000


def _decimal(name: str, value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError):
        raise ToolFailure(
            shape_error(name, f"{name} must be a number, got {value!r}").info
        ) from None
    if not parsed.is_finite():
        raise ToolFailure(shape_error(name, f"{name} must be a finite number").info)
    return parsed


def _usd(value: Decimal) -> str:
    return fmt_decimal(value.quantize(_CENT, rounding=ROUND_DOWN))


def _signed_pct(value: Decimal) -> str:
    text = fmt_decimal(value.quantize(_CENT, rounding=ROUND_DOWN))
    return text if value < _ZERO else f"+{text}"


def _duration(ms: int) -> str:
    hours, rest = divmod(ms, _HOUR_MS)
    minutes = rest // _MIN_MS
    if hours >= 24:
        days, hours = divmod(hours, 24)
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _stops_text(stops: RiskStops) -> str:
    parts = stops.describe()
    return "stops: " + (", ".join(parts) if parts else "none")


def _clip(text: str) -> str:
    return text if len(text) <= _DETAIL_MAX else text[: _DETAIL_MAX - 3] + "..."


def _event_line(event: AccountEventRow) -> str:
    return _clip(f"{iso_time(event.time)} {event.kind}: {event.detail}")


def _run_head(view: RunView) -> str:
    config = view.record.config
    return f"{config.label} {config.symbol} {config.timeframe}"


def _equity_now(view: RunView) -> Decimal:
    if view.current_value is not None:
        return view.current_value
    if view.equity:
        return view.equity[-1].equity
    return view.record.config.start_value


def _line_for(view: RunView) -> str:
    perf = view.performance
    equity = _usd(_equity_now(view))
    return (
        f"{view.record.config.run_id} {view.record.state.status}: {_run_head(view)}, "
        f"equity {equity} USDT, return {_signed_pct(perf.return_pct)}%, {perf.fills} fills"
    )


def _detail_lines(view: RunView) -> list[str]:
    config = view.record.config
    state = view.record.state
    perf = view.performance
    head = (
        f"live run {config.run_id} {state.status}: {_run_head(view)}, "
        f"runtime {_duration(perf.runtime_ms)}"
    )
    if state.stop_reason and state.status != "running":
        head += f", ended: {state.stop_reason}"
    equity = (
        f"equity {_usd(_equity_now(view))} USDT vs start {_usd(config.start_value)} "
        f"({_signed_pct(perf.return_pct)}%), realised {_usd(perf.realized)} USDT, "
        f"unrealised {_usd(perf.unrealized)} USDT"
    )
    paid = {a: v for a, v in sorted(perf.fees.items()) if v != _ZERO}
    fees = ", ".join(f"{fmt_decimal(v)} {a}" for a, v in paid.items()) or "0"
    apr = (
        "APR n/a (shown after 24 h)"
        if perf.apr_pct is None
        else f"APR {_signed_pct(perf.apr_pct)}%"
    )
    drawdown = "n/a" if perf.max_drawdown_pct is None else f"{perf.max_drawdown_pct:.2f}%"
    stats = f"{apr}, max drawdown {drawdown}, fees {fees}, fills {perf.fills}"
    if perf.sharpe is not None:
        stats += f", sharpe {perf.sharpe:.2f}, sortino {perf.sortino or 0.0:.2f}"
    lines = [head, equity, stats, _stops_text(config.stops)]
    if config.parent_agent_id is not None:
        lines.insert(1, f"child run of {config.parent_agent_id}")
    lines += _order_lines(view)
    if view.fills:
        recent = view.fills[-_FILLS_SHOWN:]
        lines.append(
            "last fills: "
            + "; ".join(
                f"{f.side} {fmt_decimal(f.qty)} @ {fmt_decimal(f.price)}" for f in reversed(recent)
            )
        )
    lines += [_event_line(e) for e in view.events[-_EVENTS_SHOWN:]]
    return lines[:_LIST_LIMIT]


def _order_lines(view: RunView) -> list[str]:
    open_orders = [
        o for o in view.open_orders if o.status in (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)
    ]
    lines = [
        f"open order {o.order_id} {o.side} {o.type} {fmt_decimal(o.orig_qty)} {o.symbol}"
        for o in open_orders[:_ORDERS_SHOWN]
    ]
    if len(open_orders) > _ORDERS_SHOWN:
        lines.append(f"+{len(open_orders) - _ORDERS_SHOWN} more open orders")
    return lines or ["open orders: none"]


def _released_text(released: Mapping[str, Decimal]) -> str:
    if not released:
        return "nothing released"
    return "released to spot: " + ", ".join(
        f"{fmt_decimal(v)} {a}" for a, v in sorted(released.items())
    )


def _view_dict(view: RunView) -> dict[str, Any]:
    config = view.record.config
    state = view.record.state
    perf = view.performance
    return {
        "run_id": config.run_id,
        "status": state.status,
        "parent_agent_id": config.parent_agent_id,
        "label": config.label,
        "symbol": config.symbol,
        "timeframe": config.timeframe,
        "start_value": fmt_decimal(config.start_value),
        "current_value": None if view.current_value is None else fmt_decimal(view.current_value),
        "return_pct": fmt_decimal(perf.return_pct),
        "realized": fmt_decimal(perf.realized),
        "unrealized": fmt_decimal(perf.unrealized),
        "apr_pct": None if perf.apr_pct is None else fmt_decimal(perf.apr_pct),
        "max_drawdown_pct": perf.max_drawdown_pct,
        "fills": perf.fills,
        "stops": config.stops.describe(),
        "stop_reason": state.stop_reason,
        "events": [
            {"time": e.time, "kind": e.kind, "detail": e.detail}
            for e in view.events[-_EVENTS_SHOWN:]
        ],
    }


class LiveTools:
    def __init__(self, live: LiveControl, supervisor: Supervisor | None = None) -> None:
        self._live = live
        self._supervisor = supervisor

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.start_live,
            name="start_live",
            description="Run a saved strategy (name or name@version) or code on live Binance "
            "prices with virtual money. The quote amount is reserved from the spot wallet into "
            "the run's own wallet; the run trades only from there. The strategy is called on "
            "each closed candle and its orders fill on the live book. Optional stops: "
            "stop_loss_pct and take_profit_pct (of the start value), stop_below and stop_above "
            "(price levels). At most a few runs at once; over the limit gives live_limit.",
        )
        server.add_tool(
            self.get_live,
            name="get_live",
            description="Without run_id: one line per live run. With run_id: status, runtime, "
            "equity and return against the start, realised and unrealised P&L, APR (after 24 h), "
            "drawdown, fees, open orders, the last fills and events, and the stops.",
        )
        server.add_tool(
            self.stop_live,
            name="stop_live",
            description="Stop a live run. close=false returns the funds as they are; close=true "
            "market-sells the base asset first. Either way the run's funds go back to spot and "
            "its open orders are cancelled.",
        )

    @reports_failures
    async def start_live(
        self,
        symbol: str,
        timeframe: str,
        quote: str,
        strategy: str | None = None,
        code: str | None = None,
        base: str | None = None,
        params: dict[str, Any] | None = None,
        stop_loss_pct: str | None = None,
        take_profit_pct: str | None = None,
        stop_below: str | None = None,
        stop_above: str | None = None,
        agent_id: str | None = None,
        market: str = "spot",
    ) -> CallToolResult:
        with tool_errors():
            if (strategy is None) == (code is None):
                raise ToolFailure(
                    shape_error("strategy", "give exactly one of strategy or code").info
                )
            if agent_id is not None and check_market(market) == "futures":
                raise ToolFailure(
                    shape_error(
                        "market", "a futures run takes quote only, and no parent session"
                    ).info
                )
            stops = RiskStops(
                stop_loss_pct=_decimal("stop_loss_pct", stop_loss_pct),
                take_profit_pct=_decimal("take_profit_pct", take_profit_pct),
                stop_below=_decimal("stop_below", stop_below),
                stop_above=_decimal("stop_above", stop_above),
            )
            quote_value = _decimal("quote", quote) or _ZERO
            if agent_id is not None:
                view = await self._start_child(
                    agent_id,
                    symbol,
                    strategy,
                    code,
                    quote_value,
                    params,
                    stops,
                    _decimal("base", base),
                )
            else:
                req = StartRequest(
                    symbol=symbol.upper(),
                    timeframe=timeframe,
                    quote=quote_value,
                    strategy=strategy,
                    code=code,
                    base=_decimal("base", base),
                    params=params,
                    stops=stops,
                    market=market,
                )
                view = await self._live.start(req)
        config = view.record.config
        step = TIMEFRAME_MS[config.timeframe]
        first_close = (view.record.state.last_candle or 0) + 2 * step
        text = (
            f"live run {config.run_id} running: {_run_head(view)}, reserved "
            f"{_usd(config.start_quote)} {config.quote_asset}, {_stops_text(config.stops)}, "
            f"first candle at {iso_time(first_close)}"
        )
        return _text(text, {"run": _view_dict(view)})

    async def _start_child(
        self,
        agent_id: str,
        symbol: str,
        strategy: str | None,
        code: str | None,
        quote: Decimal,
        params: dict[str, Any] | None,
        stops: RiskStops,
        base: Decimal | None = None,
    ) -> RunView:
        """A supervisor's child: a saved version (name@version) from its allowed strategies."""
        if self._supervisor is None:
            raise ToolFailure(shape_error("agent_id", "supervision is not available").info)
        # Code and a base amount are refused by the supervisor itself, as agent_limit, and the
        # refusal is journaled with the session.
        name: str = ""
        version: int | None = None
        if code is None:
            if not strategy:
                raise ToolFailure(
                    shape_error(
                        "strategy", "a child run takes name or name@version of an allowed strategy"
                    ).info
                )
            try:
                name, version = strategy_ref(strategy, None)
            except DomainError as exc:
                raise ToolFailure(exc.info) from None
        return await self._supervisor.start_child(
            agent_id,
            ChildRequest(
                strategy=name,
                version=version,
                quote=quote,
                symbol=symbol.upper(),
                params=dict(params or {}),
                stops=stops,
                base=base,
                code=code,
            ),
        )

    @reports_failures
    async def get_live(
        self, run_id: str | None = None, agent_id: str | None = None
    ) -> CallToolResult:
        with tool_errors():
            if run_id is None and agent_id is not None:
                if self._supervisor is None:
                    raise ToolFailure(shape_error("agent_id", "supervision is not available").info)
                children = await self._supervisor.children(agent_id)
                if not children:
                    return _text(f"no child runs of {agent_id}", {"runs": []})
                lines = [_line_for(v) for v in children]
                return _text("\n".join(lines), {"runs": [_view_dict(v) for v in children]})
            if run_id is None:
                views = await self._live.runs(_LIST_LIMIT)
                if not views:
                    return _text("no live runs; start one with start_live")
                lines = [_line_for(v) for v in views]
                return _text("\n".join(lines), {"runs": [_view_dict(v) for v in views]})
            view = await self._live.view(run_id)
        return _text("\n".join(_detail_lines(view)), {"run": _view_dict(view)})

    @reports_failures
    async def stop_live(
        self, run_id: str, close: bool = False, agent_id: str | None = None
    ) -> CallToolResult:
        with tool_errors():
            if agent_id is not None:
                if self._supervisor is None:
                    raise ToolFailure(shape_error("agent_id", "supervision is not available").info)
                result: StopResult = await self._supervisor.stop_child(agent_id, run_id, close)
            else:
                result = await self._live.stop(run_id, close)
        view = result.view
        perf = view.performance
        text = (
            f"live run {view.record.config.run_id} {view.record.state.status}: "
            f"return {_signed_pct(perf.return_pct)}%, realised {_usd(perf.realized)} USDT, "
            f"unrealised {_usd(perf.unrealized)} USDT, {perf.fills} fills; "
            f"{_released_text(result.released)}"
        )
        released = {a: fmt_decimal(v) for a, v in result.released.items()}
        return _text(text, {"run": _view_dict(view), "released": released})
