"""F27 bar replay: a forward-only replay over stored candles, with a virtual wallet and the
exchange engine (the backtest rules). The state of a session is rebuilt from its stored events,
in order, so after a restart no bar is revealed or filled twice."""

import asyncio
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from secrets import token_hex
from typing import Any

from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS, ReplayEvent, ReplayRow, ReplayStore
from papertrading.application.run_backtest import collect_run
from papertrading.application.runs import (
    BacktestRequest,
    RunRecord,
    RunRegistry,
    RunStatus,
    invalid_request,
)
from papertrading.domain.engine.magnifier import complete_blocks, smaller_timeframe
from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine, to_request
from papertrading.domain.errors import fmt_decimal
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Balance, Candle, Fill, Order
from papertrading.domain.replay.session import (
    MAX_BARS,
    MAX_OPEN_SESSIONS,
    MAX_STEP,
    ReplayCursor,
    closed_error,
    count_until,
    indicator_values,
    jump_to,
    limit_error,
    no_data_error,
    not_found_error,
    parse_indicator,
    too_many_bars_error,
    visible,
)

KIND_REPLAY = "replay"  # a saved run of a replay: not an attempt, not in the guard
OPEN = "open"
STOPPED = "stopped"


@dataclass(frozen=True)
class ReplayRequest:
    symbol: str
    timeframe: str
    start: int  # ms, first bar of the stored range (inclusive)
    end: int  # ms, end of the range (exclusive)
    initial_quote: Decimal = Decimal("10000")
    at: int | None = None  # ms, the bar the replay starts on; default: start
    bar_magnifier: bool = False


@dataclass(frozen=True)
class ReplayView:
    row: ReplayRow
    revealed: int
    total: int
    time: int | None
    balances: list[Balance]
    open_orders: list[Order]
    equity: Decimal | None
    fills: int
    fill_rows: list[Fill]
    quote_asset: str
    base_asset: str

    @property
    def at_end(self) -> bool:
        return self.revealed >= self.total

    def to_dict(self) -> dict[str, Any]:
        row = self.row
        return {
            "replay_id": row.replay_id,
            "status": row.status,
            "symbol": row.symbol,
            "timeframe": row.timeframe,
            "start": row.start,
            "end": row.end,
            "initial_quote": row.initial_quote,
            "bar_magnifier": row.bar_magnifier,
            "revealed": self.revealed,
            "total": self.total,
            "time": self.time,
            "at_end": self.at_end,
            "equity": None if self.equity is None else fmt_decimal(self.equity),
            "balances": [
                {"asset": b.asset, "free": fmt_decimal(b.free), "locked": fmt_decimal(b.locked)}
                for b in self.balances
            ],
            "open_orders": [order_dict(order) for order in self.open_orders],
            "fills": self.fills,
            "fill_rows": [fill_dict(fill) for fill in self.fill_rows],
            "run_id": row.run_id,
        }


@dataclass(frozen=True)
class BarsView:
    view: ReplayView
    bars: list[Candle]
    indicators: dict[str, float | None]

    def to_dict(self) -> dict[str, Any]:
        return {
            "replay": self.view.to_dict(),
            "bars": [
                {"t": c.t, "o": c.o, "h": c.h, "l": c.l, "c": c.c, "v": c.v} for c in self.bars
            ],
            "indicators": dict(self.indicators),
        }


def order_dict(order: Order) -> dict[str, Any]:
    return {
        "order_id": order.order_id,
        "side": order.side.value,
        "type": order.type.value,
        "status": order.status.value,
        "price": None if order.price is None else fmt_decimal(order.price),
        "orig_qty": fmt_decimal(order.orig_qty),
        "executed_qty": fmt_decimal(order.executed_qty),
    }


def fill_dict(fill: Fill) -> dict[str, Any]:
    return {
        "time": fill.time,
        "side": fill.side.value,
        "quantity": fmt_decimal(fill.qty),
        "price": fmt_decimal(fill.price),
        "fee": fmt_decimal(fill.commission),
        "fee_asset": fill.commission_asset,
        "order_id": fill.order_id,
        "trade_id": fill.trade_id,
    }


@dataclass(frozen=True)
class PlacedOrder:
    view: ReplayView
    order: Order

    def to_dict(self) -> dict[str, Any]:
        return {"replay": self.view.to_dict(), "order": order_dict(self.order)}


@dataclass(frozen=True)
class StopView:
    view: ReplayView
    record: RunRecord

    def to_dict(self) -> dict[str, Any]:
        metrics = self.record.metrics
        summary: dict[str, Any] = {"run_id": self.record.run_id, "kind": self.record.kind}
        if metrics is not None:
            summary.update(
                total_return_pct=metrics.total_return_pct,
                final_equity=metrics.final_equity,
                fees_paid=metrics.fees_paid,
                max_drawdown_pct=metrics.max_drawdown_pct,
                trades=metrics.trades_all.trades,
            )
        return {"replay": self.view.to_dict(), "run": summary}


@dataclass
class _Live:
    row: ReplayRow
    info: SymbolInfo
    bars: tuple[Candle, ...]
    engine: Engine
    revealed: int = 0


class _SmallCandles(Mapping[int, Sequence[Candle]]):
    """The smaller candles of one bar, read from the store when the matcher asks for that bar.
    Only the bar being matched is read, and it is already revealed."""

    def __init__(self, market: MarketDataService, symbol: str, timeframe: str) -> None:
        self._market = market
        self._symbol = symbol
        self._step = TIMEFRAME_MS[timeframe]
        self._small = smaller_timeframe(timeframe) or timeframe
        self._small_step = TIMEFRAME_MS[self._small]

    def __getitem__(self, t: int) -> Sequence[Candle]:
        loaded = self._market.load(self._symbol, self._small, t, t + self._step)
        found = complete_blocks(loaded.candles, [t], self._step, self._small_step)
        if t not in found:
            raise KeyError(t)
        return found[t]

    def __iter__(self) -> Iterator[int]:
        return iter(())

    def __len__(self) -> int:
        return 0


def check_request(req: ReplayRequest) -> None:
    if req.timeframe not in TIMEFRAME_MS:
        raise invalid_request("timeframe", f"timeframe must be one of {', '.join(TIMEFRAME_MS)}")
    if req.start < 0 or req.start >= req.end:
        raise invalid_request("start", "start must be before end (ms since the epoch, UTC)")
    if not req.initial_quote.is_finite():
        raise invalid_request("initial_quote", "initial_quote must be a finite number")
    if req.initial_quote <= 0:
        raise invalid_request("initial_quote", "initial_quote must be greater than 0")
    if req.at is not None and not req.start <= req.at < req.end:
        raise invalid_request("at", "at must be inside the range, from start up to end")


def _fills_until(live: _Live) -> list[Fill]:
    """The fills whose bar is revealed: nothing after the cursor is shown."""
    if live.revealed == 0:
        return []
    cursor_time = live.bars[live.revealed - 1].t
    return [fill for fill in live.engine.account.fills() if fill.time <= cursor_time]


def _reveal_event(to: int) -> ReplayEvent:
    return ReplayEvent("reveal", json.dumps({"to": to}))


class ReplayService:
    def __init__(
        self,
        store: ReplayStore,
        market: MarketDataService,
        registry: RunRegistry,
        clock: Callable[[], int],
        new_id: Callable[[], str] | None = None,
    ) -> None:
        self._store = store
        self._market = market
        self._registry = registry
        self._clock = clock
        self._new_id = new_id or (lambda: f"p-{token_hex(4)}")
        self._live: dict[str, _Live] = {}
        self._lock = asyncio.Lock()

    async def start(self, req: ReplayRequest) -> ReplayView:
        check_request(req)
        async with self._lock:
            if await asyncio.to_thread(self._store.open_count) >= MAX_OPEN_SESSIONS:
                raise limit_error()
            info = await self._market.symbol_info(req.symbol)
            symbols = await self._market.symbols()
            fees = (await self._market.fees()).get(req.symbol, FeeSchedule())
            bars = self._bars(req.symbol, req.timeframe, req.start, req.end)
            first = count_until(bars, req.start if req.at is None else req.at)
            if not bars or first == 0:
                raise no_data_error(req.symbol, req.timeframe)
            row = ReplayRow(
                replay_id=self._new_id(),
                symbol=req.symbol,
                timeframe=req.timeframe,
                start=req.start,
                end=req.end,
                initial_quote=str(req.initial_quote),
                bar_magnifier=req.bar_magnifier,
                status=OPEN,
                created=self._clock(),
                revealed=first,
            )
            live = self._new_live(row, info, symbols, fees, bars)
            event = _reveal_event(first)
            self._apply(live, event)
            await asyncio.to_thread(self._store.create, row, [event])
            self._live[row.replay_id] = live
            return self._view(live)

    async def status(self, replay_id: str) -> ReplayView:
        async with self._lock:
            return self._view(await self._live_for(replay_id))

    async def step(self, replay_id: str, count: int) -> ReplayView:
        if count < 1:
            raise invalid_request("n", "n must be 1 or more")
        if count > MAX_STEP:
            raise too_many_bars_error("steps", MAX_STEP)
        async with self._lock:
            live = await self._open(replay_id)
            target = min(live.revealed + count, len(live.bars))
            if target > live.revealed:
                await self._record(live, [_reveal_event(target)])
            return self._view(live)

    async def jump(self, replay_id: str, time_ms: int) -> ReplayView:
        async with self._lock:
            live = await self._open(replay_id)
            target = jump_to(ReplayCursor(live.bars, live.revealed), time_ms).revealed
            if target > live.revealed:
                await self._record(live, [_reveal_event(target)])
            return self._view(live)

    async def bars(
        self,
        replay_id: str,
        limit: int = 50,
        to: int | None = None,
        indicators: Sequence[str] = (),
    ) -> BarsView:
        if limit < 1:
            raise invalid_request("limit", "limit must be 1 or more")
        if limit > MAX_BARS:
            raise too_many_bars_error("bars", MAX_BARS)
        for name in indicators:
            parse_indicator(name)
        async with self._lock:
            live = await self._live_for(replay_id)
            cursor = ReplayCursor(live.bars, live.revealed)
            shown = list(visible(cursor, limit, to))
            values = indicator_values(visible(cursor, len(live.bars), to), list(indicators))
            return BarsView(self._view(live), shown, values)

    async def place_order(self, replay_id: str, intent: Mapping[str, Any]) -> PlacedOrder:
        body = dict(intent)
        async with self._lock:
            live = await self._open(replay_id)
            if live.revealed == 0:
                raise no_data_error(live.row.symbol, live.row.timeframe)
            order = live.engine.place(
                to_request(body, live.row.symbol), live.bars[live.revealed - 1]
            )
            event = ReplayEvent("place", json.dumps(body, sort_keys=True))
            await self._persist(live, [event])
            return PlacedOrder(self._view(live), order)

    async def cancel_order(self, replay_id: str, order_id: int) -> ReplayView:
        async with self._lock:
            live = await self._open(replay_id)
            await self._record(live, [ReplayEvent("cancel", json.dumps({"order_id": order_id}))])
            return self._view(live)

    async def stop(self, replay_id: str) -> StopView:
        async with self._lock:
            live = await self._open(replay_id)
            now = self._clock()
            stop_event = ReplayEvent("stop", "{}")
            self._apply(live, stop_event)
            record = self._registry.create(
                BacktestRequest(
                    code="",
                    symbol=live.row.symbol,
                    timeframe=live.row.timeframe,
                    start=live.row.start,
                    end=live.row.end,
                    initial_quote=Decimal(live.row.initial_quote),
                    bar_magnifier=live.row.bar_magnifier,
                ),
                now,
            )
            record.kind = KIND_REPLAY
            record.bars = live.revealed
            record.quote_asset = live.info.quote_asset
            collect_run(record, live.engine, list(live.bars), live.info)
            record.warnings = [notice.message for notice in record.notices]
            record.status = RunStatus.DONE
            record.timings["finished"] = self._clock()
            await self._registry.save(record)
            await asyncio.to_thread(
                self._store.stop, live.row.replay_id, [stop_event], record.run_id, now
            )
            live.row = replace(live.row, status=STOPPED, run_id=record.run_id, stopped=now)
            return StopView(self._view(live), record)

    # Internal

    async def _open(self, replay_id: str) -> _Live:
        live = await self._live_for(replay_id)
        if live.row.status != OPEN:
            raise closed_error()
        return live

    async def _live_for(self, replay_id: str) -> _Live:
        cached = self._live.get(replay_id)
        if cached is not None:
            return cached
        row = await asyncio.to_thread(self._store.get, replay_id)
        if row is None:
            raise not_found_error(replay_id)
        stored = await asyncio.to_thread(self._store.events, replay_id)
        info = await self._market.symbol_info(row.symbol)
        symbols = await self._market.symbols()
        fees = (await self._market.fees()).get(row.symbol, FeeSchedule())
        bars = self._bars(row.symbol, row.timeframe, row.start, row.end)
        live = self._new_live(row, info, symbols, fees, bars)
        for event in stored:
            self._apply(live, event)
        self._live[replay_id] = live
        return live

    async def _record(self, live: _Live, events: list[ReplayEvent]) -> None:
        for event in events:
            self._apply(live, event)
        await self._persist(live, events)

    async def _persist(self, live: _Live, events: list[ReplayEvent]) -> None:
        await asyncio.to_thread(self._store.append, live.row.replay_id, events, live.revealed)

    def _new_live(
        self,
        row: ReplayRow,
        info: SymbolInfo,
        symbols: Mapping[str, SymbolInfo],
        fees: FeeSchedule,
        bars: tuple[Candle, ...],
    ) -> _Live:
        settings = BacktestSettings(
            symbol=row.symbol,
            initial_balances={
                info.quote_asset: Decimal(row.initial_quote),
                info.base_asset: Decimal(0),
            },
            fees=fees,
        )
        small = None
        if row.bar_magnifier and smaller_timeframe(row.timeframe) is not None:
            small = _SmallCandles(self._market, row.symbol, row.timeframe)
        return _Live(row=row, info=info, bars=bars, engine=Engine(settings, symbols, small))

    def _bars(self, symbol: str, timeframe: str, start: int, end: int) -> tuple[Candle, ...]:
        loaded = self._market.load(symbol, timeframe, start, end)
        return tuple(c for c in loaded.candles if start <= c.t < end)

    def _apply(self, live: _Live, event: ReplayEvent) -> None:
        """Run one event on the engine: the same path for new events and for a rebuild."""
        body: dict[str, Any] = json.loads(event.payload)
        if event.kind == "reveal":
            target = int(body["to"])
            while live.revealed < target:
                live.engine.process(live.bars[live.revealed])
                live.revealed += 1
            return
        candle = live.bars[live.revealed - 1]
        if event.kind == "place":
            live.engine.place(to_request(body, live.row.symbol), candle)
        elif event.kind == "cancel":
            live.engine.cancel(int(body["order_id"]), candle)
        elif event.kind == "stop":
            live.engine.cancel_open(candle)

    def _view(self, live: _Live) -> ReplayView:
        wallet = live.engine.wallet
        base, quote = live.info.base_asset, live.info.quote_asset
        last = live.bars[live.revealed - 1] if live.revealed else None
        equity = None
        if last is not None:
            equity = wallet.balance(quote).total + wallet.balance(base).total * Decimal(str(last.c))
        return ReplayView(
            row=replace(live.row, revealed=live.revealed),
            revealed=live.revealed,
            total=len(live.bars),
            time=None if last is None else last.t,
            balances=wallet.balances(),
            open_orders=live.engine.account.open_orders(live.row.symbol),
            equity=equity,
            fills=len(live.engine.account.fills()),
            fill_rows=_fills_until(live),
            quote_asset=quote,
            base_asset=base,
        )
