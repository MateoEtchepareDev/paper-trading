"""Algo orders in a backtest (F26 B1): TWAP and VP run on the engine's candles. A child order is
placed through the engine and fills on the candle matcher's rules, like a strategy's order. The
market is the candle close with the backtest's half spread; the minute volume is the volume of
the candles that opened in the minute before the tick (exact for 1m candles)."""

from collections import deque
from collections.abc import Sequence
from decimal import Decimal
from typing import Protocol

from papertrading.domain.algo import (
    AlgoRequest,
    AlgoState,
    AlgoStatus,
    Market,
    check_request,
)
from papertrading.domain.errors import DomainError, ErrorCode, ErrorInfo
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle, Order, OrderRequest, OrderStatus

MINUTE = 60_000
_BPS = Decimal("10000")
_ZERO = Decimal("0")
_OPEN = (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)


class AlgoVenue(Protocol):
    def place(self, req: OrderRequest, candle: Candle) -> Order: ...

    def children(self, order_ids: Sequence[int]) -> list[Order]: ...

    def cancel_child(self, order_id: int, candle: Candle) -> None: ...


class EngineAlgos:
    def __init__(self, info: SymbolInfo, half_spread_bps: Decimal, futures: bool) -> None:
        self._info = info
        self._half_spread = half_spread_bps / _BPS
        self._futures = futures
        self._volumes: deque[tuple[int, Decimal]] = deque()
        self._next_id = 1
        self.states: list[AlgoState] = []

    def working(self) -> list[AlgoState]:
        return [s for s in self.states if s.status is AlgoStatus.WORKING]

    def place(self, req: AlgoRequest, venue: AlgoVenue, candle: Candle) -> AlgoState:
        """Check the request against the book of working orders, then start it at this candle.
        Its first slot is decided at once, as a strategy's order is placed at this candle."""
        same = [s for s in self.working() if s.request.kind is req.kind]
        check_request(req, self._info, Decimal(str(candle.c)), len(same))
        state = AlgoState(self._next_id, "backtest", req, candle.t)
        self._next_id += 1
        self.states.append(state)
        self._advance(state, venue, candle)
        return state

    def cancel(self, algo_id: int, venue: AlgoVenue, candle: Candle) -> None:
        state = next((s for s in self.states if s.algo_id == algo_id), None)
        if state is None or not state.cancel():
            raise DomainError(
                ErrorInfo(
                    code=ErrorCode.ORDER_NOT_FOUND,
                    message=f"Algo order {algo_id} was not found or has ended.",
                    hint="only a working algo order can be cancelled",
                    location="algoId",
                )
            )
        for order in venue.children(state.children):
            if order.status in _OPEN:
                venue.cancel_child(order.order_id, candle)
        state.observe(venue.children(state.children))

    def tick(self, candle: Candle, venue: AlgoVenue) -> None:
        self._volumes.append((candle.t, Decimal(str(candle.v))))
        while self._volumes and self._volumes[0][0] < candle.t - MINUTE:
            self._volumes.popleft()
        for state in self.working():
            self._advance(state, venue, candle)

    def _market(self, candle: Candle) -> Market:
        close = Decimal(str(candle.c))
        volume = sum((v for t, v in self._volumes if candle.t - MINUTE <= t < candle.t), _ZERO)
        return Market(
            bid=close * (1 - self._half_spread),
            ask=close * (1 + self._half_spread),
            minute_volume=volume,
            info=self._info,
        )

    def _advance(self, state: AlgoState, venue: AlgoVenue, candle: Candle) -> None:
        orders = venue.children(state.children)
        state.observe(orders)
        req = state.next_child(candle.t, self._market(candle), _any_open(orders))
        if req is not None:
            self._send(state, venue, req, candle)
        state.settle(candle.t, _any_open(venue.children(state.children)))

    def _send(self, state: AlgoState, venue: AlgoVenue, req: OrderRequest, candle: Candle) -> None:
        try:
            order = venue.place(req, candle)
        except DomainError as exc:
            state.last_error = exc.info.code
            return
        state.children.append(order.order_id)
        state.last_error = None


def _any_open(orders: Sequence[Order]) -> bool:
    return any(o.status in _OPEN for o in orders)
