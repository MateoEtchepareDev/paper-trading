"""Live TWAP and VP algo orders (F26 B1), spot and futures. The rules and the state are in
domain/algo.py; this service decides when each minute's child order goes out, places it through a
venue, and saves the state after every change. A restart reloads the saved states and resumes at
the next minute with the executed quantity kept (the children are in the account's journal)."""

import asyncio
import contextlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from papertrading.domain.algo import (
    AlgoRequest,
    AlgoState,
    AlgoStatus,
    Market,
    check_request,
    state_from_dict,
)
from papertrading.domain.errors import DomainError, ErrorCode, ErrorInfo, fmt_decimal
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Order, OrderRequest, OrderStatus

TICK_S = 1.0
PERSON = "person"
_OPEN = (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)


class AlgoStore(Protocol):
    def save(self, record: Mapping[str, Any]) -> None: ...

    def load_all(self) -> list[dict[str, Any]]: ...


class AlgoVenue(Protocol):
    async def info(self, symbol: str) -> SymbolInfo: ...

    async def hold(self, symbol: str) -> None: ...

    async def release(self, symbol: str) -> None: ...

    async def reference(self, symbol: str) -> Decimal | None: ...

    async def book_top(self, symbol: str) -> tuple[Decimal | None, Decimal | None]: ...

    def minute_volume(self, symbol: str, now: int) -> Decimal: ...

    async def place(self, req: OrderRequest) -> Order: ...

    async def cancel(self, order_id: int) -> None: ...

    def children(self, order_ids: list[int]) -> list[Order]: ...


@dataclass(frozen=True, slots=True)
class Venues:
    spot: AlgoVenue
    futures: AlgoVenue | None = None


def unavailable() -> DomainError:
    return DomainError(
        ErrorInfo(
            code="algo_unavailable",
            message="Algo orders are not running.",
            hint="the app started without the trading service",
            location="algo",
        )
    )


def view(state: AlgoState) -> dict[str, Any]:
    """The algo order as the API and the tools show it."""
    data: dict[str, Any] = dict(state.to_dict())
    data["remaining"] = fmt_decimal(state.remaining)
    average = state.average_price
    data["average_price"] = None if average is None else fmt_decimal(average)
    return data


def _no_market(symbol: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.NO_MARKET_DATA,
            message="No market data for the algo order yet.",
            hint=f"{symbol} has no book or trade price yet; try again in a moment",
            location="symbol",
        )
    )


def _any_open(orders: list[Order]) -> bool:
    return any(o.status in _OPEN for o in orders)


class AlgoService:
    def __init__(
        self,
        store: AlgoStore,
        venues: Venues,
        now: Callable[[], int],
    ) -> None:
        self._store = store
        self._venues = venues
        self._now = now
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._states: dict[int, AlgoState] = {}
        self._holding: set[int] = set()
        for record in store.load_all():
            state = state_from_dict(record)
            self._states[state.algo_id] = state
        self._next_id = max(self._states, default=0) + 1

    def states(self, status: AlgoStatus | None = None) -> list[AlgoState]:
        return [s for s in self._states.values() if status is None or s.status is status]

    def get(self, algo_id: int) -> AlgoState:
        state = self._states.get(algo_id)
        if state is None:
            raise DomainError(_not_found(algo_id))
        return state

    def _venue(self, futures: bool) -> AlgoVenue:
        venue = self._venues.futures if futures else self._venues.spot
        if venue is None:
            raise DomainError(unavailable().info)
        return venue

    async def place(self, req: AlgoRequest) -> AlgoState:
        async with self._lock:
            venue = self._venue(req.futures)
            info = await venue.info(req.symbol)
            await venue.hold(req.symbol)
            try:
                reference = req.limit_price or await venue.reference(req.symbol)
                if reference is None:
                    raise _no_market(req.symbol)
                working = [s for s in self.states(AlgoStatus.WORKING) if _same(s, req)]
                check_request(req, info, reference, len(working))
            except DomainError:
                await venue.release(req.symbol)
                raise
            state = AlgoState(self._next_id, PERSON, req, self._now())
            self._next_id += 1
            self._states[state.algo_id] = state
            self._holding.add(state.algo_id)
            self._store.save(state.to_dict())
            await self._advance(state)
            return state

    async def cancel(self, algo_id: int) -> AlgoState:
        async with self._lock:
            state = self.get(algo_id)
            if not state.cancel():
                raise DomainError(_not_working(algo_id))
            venue = self._venue(state.request.futures)
            for order in venue.children(state.children):
                if order.status in _OPEN:
                    await venue.cancel(order.order_id)
            state.observe(venue.children(state.children))
            self._store.save(state.to_dict())
            await self._release(state)
            return state

    async def tick(self) -> None:
        async with self._lock:
            for state in self.states(AlgoStatus.WORKING):
                await self._advance(state)

    async def _advance(self, state: AlgoState) -> None:
        venue = self._venue(state.request.futures)
        symbol = state.request.symbol
        if state.algo_id not in self._holding:
            await venue.hold(symbol)
            self._holding.add(state.algo_id)
        now = self._now()
        orders = venue.children(state.children)
        state.observe(orders)
        if state.status is AlgoStatus.WORKING:
            bid, ask = await venue.book_top(symbol)
            market = Market(
                bid=bid,
                ask=ask,
                minute_volume=venue.minute_volume(symbol, now),
                info=await venue.info(symbol),
            )
            req = state.next_child(now, market, _any_open(orders))
            if req is not None:
                await self._send(state, venue, req)
        state.settle(now, _any_open(venue.children(state.children)))
        self._store.save(state.to_dict())
        await self._release(state)

    async def _release(self, state: AlgoState) -> None:
        if state.status is AlgoStatus.WORKING or state.algo_id not in self._holding:
            return
        self._holding.discard(state.algo_id)
        await self._venue(state.request.futures).release(state.request.symbol)

    async def _send(self, state: AlgoState, venue: AlgoVenue, req: OrderRequest) -> None:
        try:
            order = await venue.place(req)
        except DomainError as exc:
            state.last_error = exc.info.code
            return
        state.children.append(order.order_id)
        state.last_error = None

    def start(self) -> None:
        """Tick every second in the background until close()."""
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _loop(self) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(TICK_S)

    async def child_orders(self, algo_id: int) -> list[Order]:
        state = self.get(algo_id)
        return self._venue(state.request.futures).children(state.children)


def _same(state: AlgoState, req: AlgoRequest) -> bool:
    return state.request.kind is req.kind and state.request.futures is req.futures


def _not_found(algo_id: int) -> ErrorInfo:
    return ErrorInfo(
        code=ErrorCode.ORDER_NOT_FOUND,
        message=f"Algo order {algo_id} was not found.",
        hint="list the algo orders to find the id",
        location="algoId",
    )


def _not_working(algo_id: int) -> ErrorInfo:
    return ErrorInfo(
        code=ErrorCode.ORDER_NOT_OPEN,
        message=f"Algo order {algo_id} is not working.",
        hint="only a WORKING algo order can be cancelled",
        location="algoId",
    )
