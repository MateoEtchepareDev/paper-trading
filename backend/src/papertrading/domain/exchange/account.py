from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal

from papertrading.domain.errors import (
    DomainError,
    duplicate_client_order_id_error,
    fmt_decimal,
    locked_insufficient_error,
    order_not_found_error,
    order_not_open_error,
    shape_error,
    too_many_algo_orders_error,
    too_many_orders_error,
    unknown_symbol_error,
)
from papertrading.domain.exchange import order_lists
from papertrading.domain.exchange.events import Event, EventType
from papertrading.domain.exchange.fees import BNB, BNB_PRICE_QUOTE, FeeSchedule, commission
from papertrading.domain.exchange.rules import (
    MAX_NUM_ALGO_ORDERS,
    MAX_NUM_ORDERS,
    check_spot_request,
    qty_for_quote,
    validate_order,
)
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import (
    LIMIT_TYPES,
    STOP_TYPES,
    Fill,
    Order,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
)

_ZERO = Decimal("0")
_STOP_BUFFER = Decimal("1.05")
_OPEN_STATUSES = frozenset({OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED})
_OCO_SELL_BELOW = frozenset({OrderType.STOP_LOSS, OrderType.STOP_LOSS_LIMIT})
_OCO_BUY_ABOVE = frozenset({OrderType.STOP_LOSS, OrderType.STOP_LOSS_LIMIT})
_CLOSE_EVENTS: dict[OrderStatus, EventType] = {
    OrderStatus.FILLED: EventType.ORDER_FILLED,
    OrderStatus.CANCELED: EventType.ORDER_CANCELED,
    OrderStatus.EXPIRED: EventType.ORDER_EXPIRED,
}


def _require_positive(value: Decimal, name: str) -> None:
    if value <= _ZERO:
        raise shape_error(name, f"{name} must be greater than 0")


def _lock_for(req: OrderRequest, info: SymbolInfo, ref_price: Decimal) -> tuple[str, Decimal]:
    if req.side is Side.SELL:
        if req.quote_order_qty is not None:
            return info.base_asset, req.quote_order_qty / ref_price * _STOP_BUFFER
        if req.quantity is None:
            raise shape_error("quantity", "SELL needs quantity or quote_order_qty")
        return info.base_asset, req.quantity
    if req.quote_order_qty is not None:
        return info.quote_asset, req.quote_order_qty
    if req.quantity is None:
        raise shape_error("quantity", "BUY needs quantity or quote_order_qty")
    if req.type in LIMIT_TYPES and req.price is not None:
        return info.quote_asset, req.price * req.quantity
    return info.quote_asset, ref_price * req.quantity * _STOP_BUFFER


def _orig_qty(req: OrderRequest, info: SymbolInfo, ref_price: Decimal) -> Decimal:
    if req.quantity is not None:
        return req.quantity
    if req.quote_order_qty is None:
        raise shape_error("quantity", "MARKET needs quantity or quote_order_qty")
    return qty_for_quote(req.quote_order_qty, ref_price, info)


def _new_order(
    req: OrderRequest,
    order_id: int,
    client_order_id: str,
    orig_qty: Decimal,
    now: int,
    list_id: int,
) -> Order:
    return Order(
        order_id=order_id,
        client_order_id=client_order_id,
        symbol=req.symbol,
        side=req.side,
        type=req.type,
        time_in_force=req.time_in_force,
        orig_qty=orig_qty,
        orig_quote_order_qty=req.quote_order_qty,
        price=req.price,
        stop_price=req.stop_price,
        trailing_delta=req.trailing_delta,
        status=OrderStatus.NEW,
        executed_qty=_ZERO,
        cummulative_quote_qty=_ZERO,
        time=now,
        update_time=now,
        source=req.source,
        source_id=req.source_id,
        order_list_id=list_id,
    )


def _check_oco_pair(above: OrderRequest, below: OrderRequest) -> None:
    if above.side is Side.SELL:
        ok = above.type is OrderType.LIMIT_MAKER and below.type in _OCO_SELL_BELOW
        hint = "SELL OCO needs LIMIT_MAKER above and STOP_LOSS or STOP_LOSS_LIMIT below"
    else:
        ok = above.type in _OCO_BUY_ABOVE and below.type is OrderType.LIMIT_MAKER
        hint = "BUY OCO needs STOP_LOSS or STOP_LOSS_LIMIT above and LIMIT_MAKER below"
    if not ok:
        raise shape_error("type", f"{hint}; got {above.type} above and {below.type} below")


def _pending_need(order: Order, info: SymbolInfo, ref_price: Decimal) -> tuple[str, Decimal]:
    """The asset and amount a pending order of a list locks when it is placed."""
    if order.side is Side.SELL:
        return info.base_asset, order.orig_qty
    if order.type in LIMIT_TYPES and order.price is not None:
        return info.quote_asset, order.price * order.orig_qty
    return info.quote_asset, ref_price * order.orig_qty * _STOP_BUFFER


def _market_step(info: SymbolInfo) -> Decimal:
    market = info.market_lot_size
    if market is not None and market.step_size > _ZERO:
        return market.step_size
    return info.lot_size.step_size


def _is_algo(order_type: OrderType, trailing_delta: int | None) -> bool:
    return order_type in STOP_TYPES or trailing_delta is not None


def _is_done(
    order: Order, info: SymbolInfo, price: Decimal, qty: Decimal, quote_qty: Decimal
) -> bool:
    if order.orig_quote_order_qty is None:
        return order.executed_qty + qty == order.orig_qty
    remaining_quote = order.orig_quote_order_qty - (order.cummulative_quote_qty + quote_qty)
    return remaining_quote <= _ZERO or remaining_quote < price * _market_step(info)


def _fill_reserve(order: Order, price: Decimal, qty: Decimal) -> Decimal:
    if order.side is Side.SELL:
        return qty
    if order.type in LIMIT_TYPES and order.price is not None:
        return order.price * qty
    return price * qty


def _order_data(order: Order) -> dict[str, str]:
    data = {
        "symbol": order.symbol,
        "side": order.side.value,
        "type": order.type.value,
        "status": order.status.value,
        "client_order_id": order.client_order_id,
        "orig_qty": fmt_decimal(order.orig_qty),
        "executed_qty": fmt_decimal(order.executed_qty),
    }
    if order.price is not None:
        data["price"] = fmt_decimal(order.price)
    if order.stop_price is not None:
        data["stop_price"] = fmt_decimal(order.stop_price)
    return data


@dataclass(frozen=True, slots=True)
class AccountState:
    """Everything the account keeps in memory, so that it can be saved and restored exactly."""

    orders: list[Order]
    fills: list[Fill]
    order_locks: dict[int, tuple[str, Decimal]]
    list_locks: dict[int, tuple[str, Decimal]]
    leg_allot: dict[int, Decimal]
    next_order_id: int
    next_trade_id: int
    next_list_id: int


class Account:
    def __init__(
        self,
        wallet: Wallet,
        symbols: Mapping[str, SymbolInfo],
        fees: FeeSchedule | Mapping[str, FeeSchedule],
        owner_id: str | None = None,
    ) -> None:
        self._wallet = wallet
        self._symbols: dict[str, SymbolInfo] = dict(symbols)
        self._default_fees = fees if isinstance(fees, FeeSchedule) else FeeSchedule()
        self._fees_by_symbol: dict[str, FeeSchedule] = (
            {} if isinstance(fees, FeeSchedule) else dict(fees)
        )
        self._owner_id = owner_id
        self._bnb_price: Decimal | None = None
        self._orders: dict[int, Order] = {}
        self._open: dict[int, Order] = {}
        self._order_locks: dict[int, tuple[str, Decimal]] = {}
        self._list_locks: dict[int, tuple[str, Decimal]] = {}
        self._leg_allot: dict[int, Decimal] = {}
        self._waiting: dict[int, Order] = {}
        self._activated: list[Order] = []
        self._fills: list[Fill] = []
        self._events: list[Event] = []
        self._next_order_id = 1
        self._next_trade_id = 1
        self._next_list_id = 1
        self._version = 0

    @property
    def owner_id(self) -> str | None:
        return self._owner_id

    @property
    def version(self) -> int:
        """Counts the mutations so far; a caller can tell whether anything changed."""
        return self._version

    def state(self) -> AccountState:
        return AccountState(
            orders=sorted(self._orders.values(), key=lambda o: o.order_id),
            fills=list(self._fills),
            order_locks=dict(self._order_locks),
            list_locks=dict(self._list_locks),
            leg_allot=dict(self._leg_allot),
            next_order_id=self._next_order_id,
            next_trade_id=self._next_trade_id,
            next_list_id=self._next_list_id,
        )

    def restore(self, state: AccountState) -> None:
        """Replace the in-memory orders, fills and locks with `state`. The wallet is not touched."""
        self._orders = {o.order_id: o for o in state.orders}
        self._open = {o.order_id: o for o in state.orders if o.status in _OPEN_STATUSES}
        self._order_locks = dict(state.order_locks)
        self._list_locks = dict(state.list_locks)
        self._leg_allot = dict(state.leg_allot)
        self._waiting = {o.order_id: o for o in state.orders if o.status is OrderStatus.PENDING_NEW}
        self._activated = []
        self._fills = list(state.fills)
        self._events = []
        self._next_order_id = state.next_order_id
        self._next_trade_id = state.next_trade_id
        self._next_list_id = state.next_list_id
        self._version += 1

    def _check_open_limits(self, symbol: str, reqs: list[OrderRequest]) -> None:
        open_here = [o for o in self._counted() if o.symbol == symbol]
        if len(open_here) + len(reqs) > MAX_NUM_ORDERS:
            raise too_many_orders_error(symbol, MAX_NUM_ORDERS)
        algo_open = sum(1 for o in open_here if _is_algo(o.type, o.trailing_delta))
        algo_new = sum(1 for r in reqs if _is_algo(r.type, r.trailing_delta))
        if algo_open + algo_new > MAX_NUM_ALGO_ORDERS:
            raise too_many_algo_orders_error(symbol, MAX_NUM_ALGO_ORDERS)

    def _counted(self) -> list[Order]:
        """The orders that count toward the limits: open ones and the pending legs of lists."""
        return [*self._open.values(), *self._waiting.values()]

    def place(self, req: OrderRequest, ref_price: Decimal, now: int) -> Order:
        check_spot_request(req)
        info = self._symbol_info(req.symbol)
        validate_order(req, info, ref_price)
        self._check_open_limits(req.symbol, [req])
        order_id = self._next_order_id
        cid = self._client_id(req.client_order_id, order_id)
        self._check_duplicates([cid])
        asset, amount = _lock_for(req, info, ref_price)
        orig_qty = _orig_qty(req, info, ref_price)
        self._wallet.lock(asset, amount)
        order = _new_order(req, order_id, cid, orig_qty, now, -1)
        self._next_order_id += 1
        self._store(order)
        self._order_locks[order_id] = (asset, amount)
        self._emit(EventType.ORDER_NEW, order, now)
        self._emit_balances({asset}, now)
        return order

    def place_oco(
        self, above: OrderRequest, below: OrderRequest, ref_price: Decimal, now: int
    ) -> tuple[Order, Order]:
        check_spot_request(above)
        check_spot_request(below)
        info = self._symbol_info(above.symbol)
        if below.symbol != above.symbol or below.side is not above.side:
            raise shape_error("symbol", "OCO legs need the same symbol and side")
        _check_oco_pair(above, below)
        if not info.oco_allowed:
            raise shape_error("type", f"{info.symbol} does not accept OCO orders")
        validate_order(above, info, ref_price)
        validate_order(below, info, ref_price)
        self._check_open_limits(above.symbol, [above, below])
        first_id = self._next_order_id
        cid_above = self._client_id(above.client_order_id, first_id)
        cid_below = self._client_id(below.client_order_id, first_id + 1)
        self._check_duplicates([cid_above, cid_below])
        asset, need_above = _lock_for(above, info, ref_price)
        _, need_below = _lock_for(below, info, ref_price)
        amount = max(need_above, need_below)
        qty_above = _orig_qty(above, info, ref_price)
        qty_below = _orig_qty(below, info, ref_price)
        list_id = self._next_list_id
        self._wallet.lock(asset, amount)
        upper = _new_order(above, first_id, cid_above, qty_above, now, list_id)
        lower = _new_order(below, first_id + 1, cid_below, qty_below, now, list_id)
        self._next_order_id += 2
        self._next_list_id += 1
        for order, need in ((upper, need_above), (lower, need_below)):
            self._store(order)
            self._leg_allot[order.order_id] = need
        self._list_locks[list_id] = (asset, amount)
        self._emit(EventType.ORDER_NEW, upper, now)
        self._emit(EventType.ORDER_NEW, lower, now)
        self._emit_balances({asset}, now)
        return upper, lower

    def place_list(
        self,
        working: OrderRequest,
        pending: Sequence[OrderRequest],
        ref_price: Decimal,
        now: int,
    ) -> tuple[Order, ...]:
        """An OTO (one pending order) or an OTOCO (a pending OCO pair). Only the working order
        locks funds now; the pending legs wait until it is fully filled, then they are placed."""
        check_spot_request(working)
        for leg in pending:
            check_spot_request(leg)
        info = self._symbol_info(working.symbol)
        order_lists.check_shape(working, pending)
        if not info.oto_allowed:
            raise shape_error("type", f"{info.symbol} does not accept OTO orders")
        if len(pending) == 2 and not info.oco_allowed:
            raise shape_error("type", f"{info.symbol} does not accept OCO orders")
        reqs = [working, *pending]
        for req in reqs:
            validate_order(req, info, ref_price)
        self._check_open_limits(working.symbol, reqs)
        first_id = self._next_order_id
        cids = [self._client_id(r.client_order_id, first_id + i) for i, r in enumerate(reqs)]
        self._check_duplicates(cids)
        asset, need_work = _lock_for(working, info, ref_price)
        list_id = self._next_list_id
        head = _new_order(
            working, first_id, cids[0], _orig_qty(working, info, ref_price), now, list_id
        )
        legs = [
            _new_order(
                r, first_id + i + 1, cids[i + 1], _orig_qty(r, info, ref_price), now, list_id
            )
            for i, r in enumerate(pending)
        ]
        for leg in legs:
            leg.status = OrderStatus.PENDING_NEW
        needs = [_pending_need(leg, info, ref_price) for leg in legs]
        order_lists.check_funding(
            working, needs, info.base_asset, info.quote_asset, self._fee_rate(working.symbol)
        )
        self._wallet.lock(asset, need_work)
        self._next_order_id += len(reqs)
        self._next_list_id += 1
        self._store(head)
        self._leg_allot[head.order_id] = need_work
        self._list_locks[list_id] = (asset, need_work)
        for leg in legs:
            self._orders[leg.order_id] = leg
            self._waiting[leg.order_id] = leg
        self._emit(EventType.ORDER_NEW, head, now)
        self._emit_balances({asset}, now)
        return (head, *legs)

    def take_activated(self) -> list[Order]:
        """The pending legs placed since the last call, so that a matcher can start them."""
        activated, self._activated = self._activated, []
        return activated

    def _fee_rate(self, symbol: str) -> Decimal:
        fees = self._fees_by_symbol.get(symbol, self._default_fees)
        return max(fees.maker, fees.taker)

    def _activate(self, list_id: int, ref_price: Decimal, now: int, touched: set[str]) -> None:
        """Place the pending legs of a list whose working order was just filled. If their funds
        are not free, they expire at once."""
        waiting = sorted(
            (o for o in self._waiting.values() if o.order_list_id == list_id),
            key=lambda o: o.order_id,
        )
        if not waiting:
            return
        info = self._symbols[waiting[0].symbol]
        needs = [_pending_need(o, info, ref_price) for o in waiting]
        asset = needs[0][0]
        amount = max(need for _, need in needs)
        for order in waiting:
            del self._waiting[order.order_id]
        touched.add(asset)
        try:
            self._wallet.lock(asset, amount)
        except DomainError:
            for order in waiting:
                order.status = OrderStatus.EXPIRED
                order.update_time = now
                self._emit(EventType.ORDER_EXPIRED, order, now)
            return
        self._list_locks[list_id] = (asset, amount)
        for order, (_, need) in zip(waiting, needs, strict=True):
            order.status = OrderStatus.NEW
            order.update_time = now
            self._open[order.order_id] = order
            self._leg_allot[order.order_id] = need
            self._activated.append(order)
            self._emit(EventType.ORDER_NEW, order, now)

    def _drop_waiting(self, list_id: int, status: OrderStatus, now: int) -> None:
        """Close the pending legs of a list that was never placed, as its working order is gone."""
        if list_id == -1:
            return
        for order in sorted(
            (o for o in self._waiting.values() if o.order_list_id == list_id),
            key=lambda o: o.order_id,
        ):
            del self._waiting[order.order_id]
            order.status = status
            order.update_time = now
            self._emit(_CLOSE_EVENTS[status], order, now)

    def cancel(self, order_id: int, now: int) -> Order:
        order = self._require_open(order_id)
        touched: set[str] = set()
        self._cancel_group(order, now, touched)
        self._emit_balances(touched, now)
        return order

    def cancel_all(self, symbol: str | None, now: int) -> list[Order]:
        touched: set[str] = set()
        canceled: list[Order] = []
        for open_id in [o.order_id for o in self.open_orders(symbol)]:
            if open_id in self._open:
                canceled.extend(self._cancel_group(self._open[open_id], now, touched))
        self._emit_balances(touched, now)
        return canceled

    def set_bnb_price(self, price: Decimal | None) -> None:
        """The latest BNBUSDT price, used for BNB fees of USDT-quoted symbols (F26). None when it
        is not known: the fee is then paid in the received asset."""
        self._bnb_price = price

    def apply_fill(
        self,
        order_id: int,
        price: Decimal,
        qty: Decimal,
        is_maker: bool,
        now: int,
        bnb_quote_price: Decimal | None = None,
    ) -> Fill:
        order = self._require_open(order_id)
        info = self._symbols[order.symbol]
        _require_positive(price, "price")
        _require_positive(qty, "qty")
        if order.orig_quote_order_qty is None:
            remaining = order.orig_qty - order.executed_qty
            if qty > remaining:
                raise shape_error(
                    "qty", f"qty {fmt_decimal(qty)} is more than {fmt_decimal(remaining)} left"
                )
        is_limit_buy = order.side is Side.BUY and order.type in LIMIT_TYPES
        if is_limit_buy and order.price is not None and price > order.price:
            raise shape_error("price", "fill price is above the order limit")
        quote_qty = price * qty
        reserve = _fill_reserve(order, price, qty)
        left = self._lock_left(order)
        if reserve > left:
            asset = info.quote_asset if order.side is Side.BUY else info.base_asset
            raise locked_insufficient_error(asset, reserve, left)
        fee, fee_asset, bnb_paid = self._commission(
            order, info, price, qty, is_maker, bnb_quote_price
        )
        done = _is_done(order, info, price, qty, quote_qty)
        sibling = self._sibling(order)
        # Everything that can fail has been checked above; only mutations follow.
        touched = {info.base_asset, info.quote_asset}
        if sibling is not None:
            self._detach(sibling, OrderStatus.EXPIRED, now, touched)
        if bnb_paid and fee > _ZERO:
            self._wallet.debit_free(BNB, fee)
            touched.add(BNB)
        charged = _ZERO if bnb_paid else fee
        if order.side is Side.BUY:
            self._settle_buy(info, reserve, quote_qty, qty, charged, fee_asset)
        else:
            self._settle_sell(info, qty, quote_qty, charged, fee_asset)
        self._reduce_lock(order, reserve)
        order.executed_qty += qty
        order.cummulative_quote_qty += quote_qty
        order.update_time = now
        fill = Fill(
            trade_id=self._next_trade_id,
            order_id=order.order_id,
            symbol=order.symbol,
            side=order.side,
            price=price,
            qty=qty,
            quote_qty=quote_qty,
            commission=fee,
            commission_asset=fee_asset,
            is_maker=is_maker,
            time=now,
        )
        self._next_trade_id += 1
        self._fills.append(fill)
        self._emit_trade(fill)
        if done:
            self._detach(order, OrderStatus.FILLED, now, touched)
            self._emit(EventType.ORDER_FILLED, order, now)
            if order.order_list_id != -1:
                self._activate(order.order_list_id, price, now, touched)
        else:
            order.status = OrderStatus.PARTIALLY_FILLED
            self._emit(EventType.ORDER_PARTIALLY_FILLED, order, now)
        if sibling is not None:
            self._emit(EventType.ORDER_EXPIRED, sibling, now)
        self._emit_balances(touched, now)
        return fill

    def expire(self, order_id: int, now: int) -> Order:
        order = self._require_open(order_id)
        touched: set[str] = set()
        self._finish(order, OrderStatus.EXPIRED, now, touched)
        self._drop_waiting(order.order_list_id, OrderStatus.EXPIRED, now)
        self._emit_balances(touched, now)
        return order

    def mark_triggered(self, order_id: int, now: int) -> None:
        order = self._require_open(order_id)
        sibling = self._sibling(order)
        if sibling is None:
            return
        touched: set[str] = set()
        self._finish(sibling, OrderStatus.EXPIRED, now, touched)
        self._emit_balances(touched, now)

    def open_orders(self, symbol: str | None = None) -> list[Order]:
        orders = [o for _, o in sorted(self._open.items()) if symbol is None or o.symbol == symbol]
        return orders

    def order(self, order_id: int) -> Order:
        order = self._orders.get(order_id)
        if order is None:
            raise order_not_found_error(order_id)
        return order

    def history(self) -> list[Order]:
        return [o for _, o in sorted(self._orders.items()) if o.order_id not in self._open]

    def fills(self) -> list[Fill]:
        return list(self._fills)

    def lock_of(self, order_id: int) -> tuple[str, Decimal] | None:
        """The asset and amount an open order holds (for an OCO leg, its share of the list lock)."""
        order = self._orders.get(order_id)
        if order is None or order_id not in self._open:
            return None
        if order.order_list_id == -1:
            return self._order_locks.get(order_id)
        list_lock = self._list_locks.get(order.order_list_id)
        if list_lock is None:
            return None
        # An OCO pair holds one shared lock: report it on its first open leg, 0 on the other,
        # so the open orders' locks add up to the wallet's locked balance.
        first_open = min(
            oid for oid in self._open if self._open[oid].order_list_id == order.order_list_id
        )
        return list_lock[0], list_lock[1] if order_id == first_open else _ZERO

    def locked_by_asset(self) -> dict[str, Decimal]:
        totals: dict[str, Decimal] = {}
        for asset, amount in [*self._order_locks.values(), *self._list_locks.values()]:
            totals[asset] = totals.get(asset, _ZERO) + amount
        return {asset: amount for asset, amount in totals.items() if amount != _ZERO}

    def drain_events(self) -> list[Event]:
        events, self._events = self._events, []
        return events

    def _symbol_info(self, symbol: str) -> SymbolInfo:
        info = self._symbols.get(symbol)
        if info is None:
            raise unknown_symbol_error(symbol)
        return info

    def _client_id(self, client_order_id: str | None, order_id: int) -> str:
        return client_order_id if client_order_id is not None else f"pt-{order_id}"

    def _check_duplicates(self, client_ids: list[str]) -> None:
        taken = {o.client_order_id for o in self._counted()}
        seen: set[str] = set()
        for cid in client_ids:
            if cid in taken or cid in seen:
                raise duplicate_client_order_id_error(cid)
            seen.add(cid)

    def _store(self, order: Order) -> None:
        self._orders[order.order_id] = order
        self._open[order.order_id] = order

    def _require_open(self, order_id: int) -> Order:
        order = self._orders.get(order_id)
        if order is None:
            raise order_not_found_error(order_id)
        if order_id not in self._open:
            raise order_not_open_error(order_id, order.status.value)
        return order

    def _legs(self, order: Order) -> list[Order]:
        if order.order_list_id == -1:
            return [order]
        return [o for _, o in sorted(self._open.items()) if o.order_list_id == order.order_list_id]

    def _sibling(self, order: Order) -> Order | None:
        if order.order_list_id == -1:
            return None
        for leg in self._legs(order):
            if leg.order_id != order.order_id:
                return leg
        return None

    def _cancel_group(self, order: Order, now: int, touched: set[str]) -> list[Order]:
        legs = self._legs(order)
        for leg in legs:
            self._finish(leg, OrderStatus.CANCELED, now, touched)
        self._drop_waiting(order.order_list_id, OrderStatus.CANCELED, now)
        return legs

    def _finish(self, order: Order, status: OrderStatus, now: int, touched: set[str]) -> None:
        self._detach(order, status, now, touched)
        self._emit(_CLOSE_EVENTS[status], order, now)

    def _detach(self, order: Order, status: OrderStatus, now: int, touched: set[str]) -> None:
        del self._open[order.order_id]
        order.status = status
        order.update_time = now
        self._release(order, touched)

    def _release(self, order: Order, touched: set[str]) -> None:
        if order.order_list_id == -1:
            asset, amount = self._order_locks.pop(order.order_id)
            if amount > _ZERO:
                self._wallet.unlock(asset, amount)
            touched.add(asset)
            return
        self._leg_allot.pop(order.order_id, None)
        self._resize_list(order.order_list_id, touched)

    def _resize_list(self, list_id: int, touched: set[str]) -> None:
        asset, current = self._list_locks[list_id]
        target = max(
            (
                self._leg_allot[leg.order_id]
                for leg in self._open.values()
                if leg.order_list_id == list_id
            ),
            default=_ZERO,
        )
        if target < current:
            self._wallet.unlock(asset, current - target)
        elif target > current:
            self._wallet.lock(asset, target - current)
        touched.add(asset)
        if target > _ZERO:
            self._list_locks[list_id] = (asset, target)
        else:
            del self._list_locks[list_id]

    def _lock_left(self, order: Order) -> Decimal:
        if order.order_list_id == -1:
            return self._order_locks[order.order_id][1]
        return self._leg_allot[order.order_id]

    def _reduce_lock(self, order: Order, amount: Decimal) -> None:
        if order.order_list_id == -1:
            asset, left = self._order_locks[order.order_id]
            self._order_locks[order.order_id] = (asset, left - amount)
            return
        self._leg_allot[order.order_id] -= amount
        asset, current = self._list_locks[order.order_list_id]
        self._list_locks[order.order_list_id] = (asset, current - amount)

    def _commission(
        self,
        order: Order,
        info: SymbolInfo,
        price: Decimal,
        qty: Decimal,
        is_maker: bool,
        bnb_quote_price: Decimal | None,
    ) -> tuple[Decimal, str, bool]:
        fees = self._fees_by_symbol.get(order.symbol, self._default_fees)
        bnb_free = self._wallet.balance(BNB).free
        if bnb_quote_price is None and info.quote_asset == BNB_PRICE_QUOTE:
            bnb_quote_price = self._bnb_price
        fee, asset = commission(
            order.side, price, qty, is_maker, info, fees, bnb_free, bnb_quote_price
        )
        if asset != BNB:
            return fee, asset, False
        if BNB not in (info.base_asset, info.quote_asset):
            return fee, asset, True
        plain_fee, plain_asset = commission(
            order.side,
            price,
            qty,
            is_maker,
            info,
            replace(fees, use_bnb=False),
            bnb_free,
            bnb_quote_price,
        )
        return fee, asset, plain_asset != BNB or plain_fee != fee

    def _settle_buy(
        self,
        info: SymbolInfo,
        reserve: Decimal,
        quote_qty: Decimal,
        qty: Decimal,
        charged: Decimal,
        fee_asset: str,
    ) -> None:
        self._wallet.debit_locked(info.quote_asset, quote_qty)
        if reserve > quote_qty:
            self._wallet.unlock(info.quote_asset, reserve - quote_qty)
        in_base = charged if fee_asset == info.base_asset else _ZERO
        received = qty - in_base
        if received > _ZERO:
            self._wallet.credit(info.base_asset, received)

    def _settle_sell(
        self, info: SymbolInfo, qty: Decimal, quote_qty: Decimal, charged: Decimal, fee_asset: str
    ) -> None:
        self._wallet.debit_locked(info.base_asset, qty)
        in_quote = charged if fee_asset == info.quote_asset else _ZERO
        received = quote_qty - in_quote
        if received > _ZERO:
            self._wallet.credit(info.quote_asset, received)

    def _emit(self, event_type: EventType, order: Order, now: int) -> None:
        self._version += 1
        self._events.append(Event(event_type, now, order.order_id, _order_data(order)))

    def _emit_trade(self, fill: Fill) -> None:
        self._version += 1
        data = {
            "trade_id": str(fill.trade_id),
            "price": fmt_decimal(fill.price),
            "qty": fmt_decimal(fill.qty),
            "quote_qty": fmt_decimal(fill.quote_qty),
            "commission": fmt_decimal(fill.commission),
            "commission_asset": fill.commission_asset,
            "is_maker": "true" if fill.is_maker else "false",
        }
        self._events.append(Event(EventType.TRADE, fill.time, fill.order_id, data))

    def _emit_balances(self, assets: set[str], now: int) -> None:
        for asset in sorted(assets):
            bal = self._wallet.balance(asset)
            data = {
                "asset": asset,
                "free": fmt_decimal(bal.free),
                "locked": fmt_decimal(bal.locked),
            }
            self._events.append(Event(EventType.BALANCE, now, None, data))
