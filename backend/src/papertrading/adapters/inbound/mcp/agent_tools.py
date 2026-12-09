"""Agent-mode tools: get_briefing (F30, with an agent session block in F31), and the session
tools of F31: start_agent, get_agent, stop_agent and log_decision. Every summary is short; the
structured part carries the same numbers."""

from decimal import Decimal, InvalidOperation
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.tools import (
    ToolFailure,
    _text,
    reports_failures,
    tool_errors,
)
from papertrading.application.agent_reports import AgentReports
from papertrading.application.agent_runner import AgentRunner
from papertrading.application.agents import (
    AgentService,
    AgentView,
    AllowRequest,
    StartRequest,
    StopResult,
)
from papertrading.application.briefing import DEFAULT_MAX_TOKENS, BriefingService
from papertrading.domain.agent.limits import parse_range
from papertrading.domain.agent.session import LLM
from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal, shape_error

LIST_LIMIT = 20


def _decimal(name: str, raw: object) -> Decimal:
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise ToolFailure(
            shape_error(name, f"{name} must be a number, for example 200").info
        ) from None


def _stops(
    raw: dict[str, Any] | None,
) -> tuple[Decimal | None, dict[str, Decimal], dict[str, Decimal]]:
    if raw is None:
        return None, {}, {}
    take = raw.get("take_profit_pct")
    below = raw.get("stop_below") or {}
    above = raw.get("stop_above") or {}
    if not isinstance(below, dict) or not isinstance(above, dict):
        raise ToolFailure(
            shape_error("stops", "stop_below and stop_above map a symbol to a price").info
        )
    return (
        None if take is None else _decimal("take_profit_pct", take),
        {str(s).upper(): _decimal("stop_below", v) for s, v in below.items()},  # pyright: ignore[reportUnknownVariableType,reportUnknownArgumentType]
        {str(s).upper(): _decimal("stop_above", v) for s, v in above.items()},  # pyright: ignore[reportUnknownVariableType,reportUnknownArgumentType]
    )


def _allowed(raw: list[dict[str, Any]] | None) -> list[AllowRequest]:
    """Each strategy as {"strategy": "name@version", "ranges": {param: {min, max} or [choices]}}.
    The version may also be given as its own key."""
    out: list[AllowRequest] = []
    for item in raw or []:
        if not isinstance(item, dict):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ToolFailure(
                shape_error(
                    "strategies", "each strategy is an object with strategy and ranges"
                ).info
            )
        ref = str(item.get("strategy", "")).strip()
        name, _, tail = ref.partition("@")
        raw_version = tail if tail else item.get("version")
        try:
            version = int(str(raw_version))
        except ValueError:
            raise ToolFailure(
                shape_error(
                    "strategies", "give the version of each strategy as a whole number"
                ).info
            ) from None
        ranges_raw = item.get("ranges") or {}
        if not isinstance(ranges_raw, dict):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ToolFailure(shape_error("ranges", "ranges maps a parameter to its range").info)
        ranges = {str(k): parse_range(str(k), v) for k, v in ranges_raw.items()}  # pyright: ignore[reportUnknownArgumentType,reportUnknownVariableType]
        out.append(AllowRequest(name=name, version=version, ranges=ranges))
    return out


def _position_line(view: AgentView) -> list[str]:
    lines: list[str] = []
    for p in view.positions:
        if p.quantity == 0:
            continue
        value = "-" if p.value is None else fmt_decimal(p.value.quantize(Decimal("0.01")))
        lines.append(
            f"  {p.symbol} {fmt_decimal(p.quantity)} avg {_fmt(p.avg_entry)} value {value} USDT"
        )
    return lines or ["  no position"]


def _fmt(value: Decimal | None) -> str:
    return "-" if value is None else fmt_decimal(value)


def _summary(view: AgentView) -> str:
    config = view.record.config
    state = view.record.state
    head = f"{config.agent_id} {state.status}"
    if state.pause_reason:
        head += f" ({state.pause_reason})"
    if state.stop_reason and state.status in ("stopped", "failed"):
        head += f" ({state.stop_reason})"
    equity = "-" if view.equity is None else fmt_decimal(view.equity.quantize(Decimal("0.01")))
    pnl = (
        "-"
        if view.equity is None
        else fmt_decimal((view.equity - config.start_value).quantize(Decimal("0.01")))
    )
    loss = "-" if view.loss_left is None else fmt_decimal(view.loss_left.quantize(Decimal("0.01")))
    lines = [
        f"{head}: {', '.join(config.symbols)} {config.timeframe}, "
        f"budget {fmt_decimal(config.budget)} {config.quote_asset}",
        f"equity {equity} {config.quote_asset}, P&L {pnl}, daily loss room {loss}",
        f"orders left this hour {view.orders_left} of {config.limits.orders_per_hour}, "
        f"position used {fmt_decimal(view.position_used_pct.quantize(Decimal('0.1')))}% of "
        f"{fmt_decimal(config.limits.max_position_pct)}%, wakes {state.wakes}",
    ]
    if config.kind == "supervise":
        lines.insert(0, f"kind supervise, {len(config.allowed)} allowed strategies")
        lines += [
            f"  {entry.ref()}: {entry.summary.get('return_pct', '-')}% backtest return"
            for entry in config.allowed
        ]
        return "\n".join(lines)
    lines += ["position:", *_position_line(view)]
    return "\n".join(lines)


def _decisions_block(view: AgentView, count: int) -> list[str]:
    rows = list(view.decisions)[: max(0, count)]
    if not rows:
        return ["journal: no decisions yet"]
    out = ["journal:"]
    for d in rows:
        out.append(f"  {d.decision_id} {d.action} ({d.trigger}): {d.reasoning[:100]}")
    return out


def _builtin_line(status: dict[str, object]) -> str:
    return (
        f"driver builtin, model {status['model']} at {status['model_host']}: "
        f"calls today {status['calls_today']} of {status['call_cap']} (session), "
        f"tokens {status['tokens_today']} of {status['token_cap']}, "
        f"last latency {status['last_latency_ms'] or '-'} ms, "
        f"model failures in a row {status['failures_in_row']}"
    )


def _structured(view: AgentView) -> dict[str, Any]:
    config = view.record.config
    state = view.record.state
    return {
        "agent_id": config.agent_id,
        "kind": config.kind,
        "driver": config.driver,
        "status": state.status,
        "pause_reason": state.pause_reason,
        "stop_reason": state.stop_reason,
        "symbols": list(config.symbols),
        "timeframe": config.timeframe,
        "budget": fmt_decimal(config.budget),
        "equity": None if view.equity is None else fmt_decimal(view.equity),
        "orders_left": view.orders_left,
        "wakes": state.wakes,
        "limits": config.limits.describe(),
    }


class AgentTools:
    def __init__(
        self,
        agents: AgentService,
        runner: AgentRunner | None = None,
        reports: AgentReports | None = None,
    ) -> None:
        self._agents = agents
        self._runner = runner
        self._reports = reports

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.start_agent,
            name="start_agent",
            description="Start an agent session: the LLM trades 1 to 3 spot symbols itself with "
            "a budget reserved from spot (quote, for example 200 USDT). timeframe: 1m, 5m, 15m "
            "(default), 1h, 4h or 1d; a wake-up comes at each close. instructions: a trading "
            "brief (2000 characters at most). limits: a map of limit names to values, tighter "
            "than the defaults only (order_types, max_position_pct 60, max_order_pct 30, "
            "orders_per_hour 6, min_gap_s 60, max_open_orders 5, price_band_pct 5, "
            "daily_loss_pct 5, total_loss_pct 20, limit_hits 5). stops: take_profit_pct, and "
            "stop_below / stop_above maps of symbol to price. silent_pause: pause after 6 "
            "wake-ups without a decision (default true). driver: external (you call the "
            "tools yourself, the default) or builtin (the app's own model answers each wake; "
            "only when the person has set a model). For builtin, wake_timeout_s (30 to 600, "
            "default 180), call_cap and token_cap per UTC day may be lower than the defaults "
            "(100 calls, 1500000 tokens). Read get_briefing(agent_id) before each decision and "
            "record it with log_decision. kind: trade (default: you place the orders) or "
            "supervise (you start and stop child runs of tested strategies, you place no orders): "
            "then give strategies, 1 to 5 saved versions as {strategy: 'name@version', ranges: "
            "{param: {min, max} or [choices]}}; they are qualified by their backtests when the "
            "session starts. min_run_hours (default 4), max_starts_per_day (4) and max_children "
            "(2) limit the children. A supervisor's timeframe defaults to 4h.",
        )
        server.add_tool(
            self.get_agent,
            name="get_agent",
            description="Without agent_id: the latest sessions, one line each. With agent_id: "
            "status, equity and P&L, positions, the limits headroom and the last journal "
            "entries (journal = how many). Use it to check a session before it trades.",
        )
        server.add_tool(
            self.stop_agent,
            name="stop_agent",
            description="action: stop (cancels its orders and returns the funds to spot; "
            "close=true sells its base first), pause or resume (an LLM pause can be resumed by "
            "the LLM), or tighten (limits: only stricter values are accepted).",
        )
        server.add_tool(
            self.log_decision,
            name="log_decision",
            description="Record the decision for the session: action (buy, sell, hold, cancel or "
            "adjust), reasoning (2 to 4 short sentences, 600 characters at most; longer is "
            "refused), confidence (0 to 1), next_check, model, and tokens_in / tokens_out. The "
            "orders placed or cancelled since the last decision are linked automatically. Call it "
            "after every wake-up.",
        )
        if self._reports is not None:
            self._register_reports(server)

    def _register_reports(self, server: FastMCP) -> None:
        server.add_tool(
            self.get_agent_report,
            name="get_agent_report",
            description="The evaluation of one session: forward return, drawdown, Sharpe, Sortino, "
            "Calmar, win rate, profit factor and exposure; decisions by action with the hit rate "
            "at 1 h and 4 h and its calibration by confidence; buy-and-hold over the same period "
            "and budget; a sign test and the excess over buy-and-hold against its noise; model "
            "calls, tokens and thinking time; and warnings with their numbers. baseline_strategy "
            "(name or name@version) adds a backtest of that saved strategy over the same period "
            "and budget. Read-only.",
        )
        server.add_tool(
            self.compare_modes,
            name="compare_modes",
            description="Compare strategy runs, trade sessions and supervisor sessions on one "
            "symbol whose periods overlap [start, end) (ms since the epoch, UTC). One row each: "
            "kind, id, label, period, return, drawdown, Sharpe, decisions, hit rate at 4 h, the "
            "excess over buy-and-hold on its own period, and its warnings. include_backtests "
            "adds saved backtests, marked as history.",
        )

    @reports_failures
    async def start_agent(
        self,
        symbols: list[str],
        quote: str,
        timeframe: str | None = None,
        instructions: str | None = None,
        limits: dict[str, Any] | None = None,
        stops: dict[str, Any] | None = None,
        silent_pause: bool = True,
        driver: str | None = None,
        wake_timeout_s: int | None = None,
        call_cap: int | None = None,
        token_cap: int | None = None,
        kind: str = "trade",
        strategies: list[dict[str, Any]] | None = None,
        min_run_hours: int | None = None,
        max_starts_per_day: int | None = None,
        max_children: int | None = None,
        market: str = "spot",
    ) -> CallToolResult:
        with tool_errors():
            take, below, above = _stops(stops)
            req = StartRequest(
                symbols=symbols,
                quote=_decimal("quote", quote),
                timeframe=timeframe,
                market=market,
                instructions=instructions,
                limits=limits,
                take_profit_pct=take,
                stop_below=below,
                stop_above=above,
                silent_pause=silent_pause,
                by=LLM,
                driver=driver,
                wake_timeout_s=wake_timeout_s,
                call_cap=call_cap,
                token_cap=token_cap,
                kind=kind,
                allowed=_allowed(strategies),
                min_run_hours=min_run_hours,
                max_starts_per_day=max_starts_per_day,
                max_children=max_children,
            )
            view = await self._agents.start(req)
        agent_id = view.record.config.agent_id
        next_step = f"Next: get_briefing(agent_id={agent_id}) then decide and log_decision"
        return _text(f"{_summary(view)}\n{next_step}", _structured(view))

    @reports_failures
    async def get_agent(self, agent_id: str | None = None, journal: int = 5) -> CallToolResult:
        with tool_errors():
            if agent_id is None:
                views = await self._agents.sessions(LIST_LIMIT)
                if not views:
                    return _text("no agent sessions yet", {"sessions": []})
                rows = [
                    f"{v.record.config.agent_id} {v.record.state.status} "
                    f"{', '.join(v.record.config.symbols)} "
                    f"budget {fmt_decimal(v.record.config.budget)} {v.record.config.quote_asset}"
                    for v in views
                ]
                return _text(
                    "\n".join(rows), {"sessions": [v.record.config.agent_id for v in views]}
                )
            view = await self._agents.view(agent_id)
        status = None if self._runner is None else self._runner.status(agent_id)
        lines = [_summary(view), *_decisions_block(view, journal)]
        if status is not None:
            lines.insert(1, _builtin_line(status))
        structured = _structured(view)
        if status is not None:
            structured["builtin"] = status
        return _text("\n".join(lines), structured)

    @reports_failures
    async def stop_agent(
        self,
        agent_id: str,
        action: str = "stop",
        close: bool = False,
        limits: dict[str, Any] | None = None,
    ) -> CallToolResult:
        with tool_errors():
            if action == "stop":
                result = await self._agents.stop(agent_id, close)
                return _text(_stopped(result), _structured(result.view))
            if action == "pause":
                view = await self._agents.pause(agent_id, LLM)
            elif action == "resume":
                view = await self._agents.resume(agent_id, LLM)
            elif action == "tighten":
                if not limits:
                    raise ToolFailure(shape_error("limits", "give the limits to tighten").info)
                view = await self._agents.tighten(agent_id, limits)
            else:
                raise ToolFailure(
                    shape_error("action", "action must be stop, pause, resume or tighten").info
                )
        return _text(_summary(view), _structured(view))

    @reports_failures
    async def log_decision(
        self,
        agent_id: str,
        action: str,
        reasoning: str,
        confidence: str | None = None,
        next_check: str | None = None,
        model: str | None = None,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
    ) -> CallToolResult:
        with tool_errors():
            data = self._agents.decision_input(
                action,
                reasoning,
                confidence,
                next_check,
                model,
                tokens_in,
                tokens_out,
                self._agents.kind_of(agent_id),
            )
            record = await self._agents.log_decision(agent_id, data)
            view = await self._agents.view(agent_id)
        placed = ", ".join(str(i) for i in record.orders_placed) or "none"
        refused = len(record.refusals)
        text = (
            f"logged decision {record.decision_id} for {agent_id}: {record.action} "
            f"({record.trigger}); orders placed {placed}; refusals {refused}; "
            f"status {view.record.state.status}"
        )
        if record.briefing_hash is None:
            text += " (no briefing read for this decision)"
        return _text(
            text, {"decision_id": record.decision_id, "orders_placed": list(record.orders_placed)}
        )

    @reports_failures
    async def get_agent_report(
        self, agent_id: str, baseline_strategy: str | None = None
    ) -> CallToolResult:
        with tool_errors():
            report = await self._reporter().report(agent_id, baseline_strategy)
        return _text(_report_text(report), report)

    @reports_failures
    async def compare_modes(
        self, symbol: str, start: int, end: int, include_backtests: bool = False
    ) -> CallToolResult:
        with tool_errors():
            result = await self._reporter().compare(symbol, start, end, include_backtests)
        return _text(_compare_text(result), result)

    def _reporter(self) -> AgentReports:
        if self._reports is None:
            raise DomainError(
                ErrorInfo(
                    code="agents_unavailable",
                    message="Agent reports are not configured.",
                    hint="start the app with its database",
                )
            )
        return self._reports


def _pct(value: Any) -> str:
    return "-" if value is None else f"{value:.2f}%"


def _report_text(report: dict[str, Any]) -> str:
    fwd = report["forward"]
    dec = report["decisions"]
    sig = report["significance"]
    lines = [
        f"{report['agent_id']} {report['kind']} {report['status']} over "
        f"{report['period']['days']:.1f} days: return {_pct(fwd['return_pct'])}, "
        f"max drawdown {_pct(fwd['max_drawdown_pct'])}, Sharpe {_num(fwd['sharpe'])}",
        f"decisions {dec['count']}: hit rate 1 h {_rate_text(dec['hit_rate_1h'])}, "
        f"4 h {_rate_text(dec['hit_rate_4h'])}; buy-and-hold "
        f"{_pct(_bh_return(report))}; excess {_pct(sig['excess_pct'])}, "
        f"noise {_pct(sig['noise_pct'])}",
    ]
    if report["baselines"]["strategy"] is not None:
        strat = report["baselines"]["strategy"]
        metrics = strat["metrics"]
        lines.append(
            f"strategy {strat['ref']}: "
            + ("no result" if metrics is None else f"return {_pct(metrics['total_return_pct'])}")
        )
    lines.extend(f"warning: {text}" for text in report["warnings"])
    return "\n".join(lines)


def _compare_text(result: dict[str, Any]) -> str:
    lines = [f"{result['symbol']}: {len(result['rows'])} row(s)"]
    for row in result["rows"]:
        lines.append(
            f"{row['kind']} {row['id']} ({row['label']}): return {_pct(row['return_pct'])}, "
            f"max drawdown {_pct(row['max_drawdown_pct'])}, excess {_pct(row['excess_pct'])}"
        )
    return "\n".join(lines)


def _bh_return(report: dict[str, Any]) -> float | None:
    bh = report["baselines"]["buy_and_hold"]
    return None if bh is None else bh["return_pct"]


def _num(value: Any) -> str:
    return "-" if value is None else f"{value:.2f}"


def _rate_text(rate: dict[str, Any]) -> str:
    return f"{_pct(rate['pct'])} of {rate['count']}"


def _stopped(result: StopResult) -> str:
    released = ", ".join(f"{fmt_decimal(v)} {a}" for a, v in sorted(result.released.items()))
    state = result.view.record.state
    lines = [f"{result.view.record.config.agent_id} {state.status} ({state.stop_reason})"]
    lines.append(f"returned to spot: {released}" if released else "returned to spot: nothing")
    return "\n".join(lines)


class BriefingTools:
    def __init__(self, briefing: BriefingService, agents: AgentService | None = None) -> None:
        self._briefing = briefing
        self._agents = agents

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.get_briefing,
            name="get_briefing",
            description="Compact market briefing for 1 to 3 symbols: trend per timeframe, RSI, "
            "MACD, ATR, volume, the book summary (walls, spread), the last closes, prior day and "
            "7-day levels, and the paper account (wallet, position, open orders) when account is "
            "true. timeframe is the shortest timeframe shown (default 15m): it gets its own trend, "
            "RSI, volume and last closes, and 1h, 4h and 1d are always added; for 15m values use "
            "timeframe=15m. Built from closed candles and the live book, so the same inputs give "
            "the same text. detail (candles, book, trades, orders) returns one section in full. "
            "max_tokens sets the budget (300 to 6000, default 2500); sections are cut in a fixed "
            "order and the cut is noted on the last line. Inside an agent session always pass "
            "agent_id: the session briefing (its account, position, limits left, what happened "
            "since the last wake and its last decisions, then the market), and log_decision then "
            "records that you read it. Its symbols and timeframe are used.",
        )

    @reports_failures
    async def get_briefing(
        self,
        symbols: list[str] | None = None,
        timeframe: str = "15m",
        account: bool = True,
        detail: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        agent_id: str | None = None,
    ) -> CallToolResult:
        with tool_errors():
            if agent_id is not None:
                if self._agents is None:
                    raise ToolFailure(
                        shape_error("agent_id", "agent sessions are not available").info
                    )
                result = await self._briefing.for_session(
                    self._agents, agent_id, detail, max_tokens
                )
            else:
                if not symbols:
                    raise ToolFailure(
                        shape_error("symbols", "give 1 to 3 symbols, for example BTCUSDT").info
                    )
                result = await self._briefing.briefing(
                    symbols, timeframe, account, detail, max_tokens
                )
        payload = result.payload()
        return _text(str(payload["text"]), payload)
