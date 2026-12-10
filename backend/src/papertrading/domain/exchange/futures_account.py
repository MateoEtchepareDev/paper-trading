"""F25 USDⓈ-M futures account: one USDT wallet, positions per symbol and side, modes, orders,
margin locks, fills, funding and liquidation.

It has the same order methods as the spot Account, so the candle matcher drives both. Position
size is signed. In one-way mode a fill that crosses zero is two steps: close, then open. In hedge
mode a leg cannot flip: a LONG leg is closed by SELL orders and a SHORT leg by BUY orders.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, Decimal

from papertrading.domain.errors import (
    DomainError,
    fmt_decimal,
    insufficient_balance_error,
    not_required_error,
    order_not_found_error,
    order_not_open_error,
    shape_error,
    unknown_symbol_error,
)
from papertrading.domain.exchange.brackets import BracketBook, BracketTable
from papertrading.domain.exchange.events import Event
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import (
    FuturesPosition,
    MarginMode,
    PositionMode,
    PositionSide,
    change_margin_mode,
    change_position_mode,
    check_leverage,
    funding_cash_flow,
    good_till_date_ms,
    initial_margin,
    liquidation_price,
    maintenance_margin,
    margin_ratio,
    notional,
    reduce_only_quantity,
    reduce_only_survives,
    settle_liquidation,
    unrealised_pnl,
)
from papertrading.domain.exchange.futures_errors import FuturesErrorCode, futures_error
from papertrading.domain.exchange.rules import validate_order
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import (
    STOP_TYPES,
    Fill,
    Order,
    OrderRequest,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
)

_ZERO = Decimal("0")
_ONE = Decimal("1")
_EIGHT_DP = Decimal("0.00000001")
_TRIGGERS = frozenset({"LAST", "MARK"})


@dataclass(slots=True)
class _Leg:
    symbol: str
    side: PositionSide
    size: Decimal = _ZERO
    entry: Decimal = _ZERO
    margin: Decimal = _ZERO  # initial margin held in the wallet for this leg


@dataclass(frozen=True, slots=True)
class LedgerRow:
    time: int
    kind: str  # fee, realised_pnl, funding, liquidation, liquidation_fee or bad_debt
    symbol: str
    amount: Decimal


@dataclass(frozen=True, slots=True)
class Liquidation:
    time: int
    symbol: str
    side: PositionSide
    size: Decimal  # signed size that was closed
    price: Decimal  # the liquidation price the position closed at
    realised: Decimal
    clearance_fee: Decimal
    bad_debt: Decimal


@dataclass(frozen=True, slots=True)
class PositionView:
    symbol: str
    side: PositionSide
    size: Decimal
    entry: Decimal
    mark: Decimal
    unrealised: Decimal
    liquidation_price: Decimal | None
    margin_ratio: Decimal
    leverage: int
    margin: Decimal


@dataclass(frozen=True, slots=True)
class FuturesPreview:
    """What an opening order would leave: the leverage (gross notional at the marks over the
    equity; infinite when the equity is not positive) and the liquidation price of its leg."""

    leverage: Decimal
    liquidation_price: Decimal | None


def _check_positive(value: Decimal, name: str) -> None:
    if value <= _ZERO:
        raise shape_error(name, f"{name} must be greater than 0")


def _round_down(value: Decimal) -> Decimal:
    return value.quantize(_EIGHT_DP, rounding=ROUND_DOWN)


def _sign(side: Side) -> Decimal:
    return _ONE if side is Side.BUY else -_ONE


def _sign_of(size: Decimal) -> Decimal:
    return _ONE if size > _ZERO else -_ONE


def _pos_error(symbol: str, hint: str) -> DomainError:
    return futures_error(
        FuturesErrorCode.POSITION_INVALID, f"Invalid position on {symbol}.", hint, "position_side"
    )


def _reducing_part(size: Decimal, side: Side, qty: Decimal) -> Decimal:
    """How much of a fill of `qty` on `side` closes an existing position of `size`."""
    if size > _ZERO and side is Side.SELL:
        return min(qty, size)
    if size < _ZERO and side is Side.BUY:
        return min(qty, -size)
    return _ZERO


def _margin_price(req: OrderRequest, ref_price: Decimal) -> Decimal:
    if req.price is not None:
        return req.price
    if req.stop_price is not None and req.type in STOP_TYPES:
        return req.stop_price
    return ref_price


def _hits(size: Decimal, price: Decimal, high: Decimal, low: Decimal) -> bool:
    if size > _ZERO:
        return low <= price
    if size < _ZERO:
        return high >= price
    return False


class FuturesAccount:
    def __init__(
        self,
        symbols: Mapping[str, SymbolInfo],
        brackets: BracketBook,
        fees: FeeSchedule,
        quote_asset: str,
        initial_quote: Decimal,
        leverage: int = 1,
        margin_mode: MarginMode = MarginMode.ISOLATED,
        position_mode: PositionMode = PositionMode.ONE_WAY,
        trigger_price_type: str = "LAST",
    ) -> None:
        if trigger_price_type not in _TRIGGERS:
            raise shape_error("trigger_price_type", "trigger_price_type must be LAST or MARK")
        self._symbols: dict[str, SymbolInfo] = dict(symbols)
        self._brackets = brackets
        self._fees = fees
        self._quote = quote_asset
        self._wallet = Wallet({quote_asset: initial_quote})
        self._default_leverage = leverage
        self._default_margin = margin_mode
        self._leverage: dict[str, int] = {}
        self._margin: dict[str, MarginMode] = {}
        self._position_mode = position_mode
        self._trigger = trigger_price_type
        self._triggers: dict[str, str] = {}
        self._legs: dict[tuple[str, PositionSide], _Leg] = {}
        self._marks: dict[str, Decimal] = {}  # the latest mark per symbol the account has seen
        self._orders: dict[int, Order] = {}
        self._open: dict[int, Order] = {}
        self._locks: dict[int, Decimal] = {}
        self._fired: set[int] = set()
        self._attached: dict[int, tuple[Decimal | None, Decimal | None]] = {}
        self._fills: list[Fill] = []
        self._ledger: list[LedgerRow] = []
        self._liquidations: list[Liquidation] = []
        self._bad_debt = _ZERO
        self._next_order_id = 1
        self._next_trade_id = 1

    # --- wallet and settings -------------------------------------------------------------

    @property
    def wallet(self) -> Wallet:
        return self._wallet

    @property
    def quote_asset(self) -> str:
        return self._quote

    @property
    def position_mode(self) -> PositionMode:
        return self._position_mode

    def trigger_price_type(self, symbol: str) -> str:
        """The trigger of new stop orders on `symbol`: LAST unless the account chose MARK."""
        return self._triggers.get(symbol, self._trigger)

    def set_trigger_price_type(self, symbol: str, trigger: str) -> None:
        """Applies to the stops placed from now on; a stop keeps the trigger it was placed with."""
        if trigger not in _TRIGGERS:
            raise shape_error("trigger_price_type", "trigger_price_type must be LAST or MARK")
        self._info(symbol)
        self._triggers[symbol] = trigger

    @property
    def bad_debt(self) -> Decimal:
        return self._bad_debt

    @property
    def liquidations(self) -> list[Liquidation]:
        return list(self._liquidations)

    def ledger(self) -> list[LedgerRow]:
        return list(self._ledger)

    def leverage(self, symbol: str) -> int:
        return self._leverage.get(symbol, self._default_leverage)

    def margin_mode(self, symbol: str) -> MarginMode:
        return self._margin.get(symbol, self._default_margin)

    def table(self, symbol: str) -> BracketTable:
        self._info(symbol)
        table = self._brackets.table_for(symbol)
        return table if table.symbol == symbol else replace(table, symbol=symbol)

    def set_leverage(self, symbol: str, leverage: int) -> None:
        """Checked against the bracket of the open notional (0 when flat). Applies to new margin."""
        check_leverage(self.table(symbol), leverage, self._open_notional(symbol))
        self._leverage[symbol] = leverage

    def set_margin_mode(self, symbol: str, requested: MarginMode) -> None:
        self._margin[symbol] = change_margin_mode(
            symbol,
            self.margin_mode(symbol),
            requested,
            self.positions(),
            {o.symbol for o in self._open.values()},
        )

    def set_position_mode(self, requested: PositionMode) -> None:
        self._position_mode = change_position_mode(
            self._position_mode, requested, self.positions(), len(self._open)
        )

    # --- positions -----------------------------------------------------------------------

    def legs(self, symbol: str | None = None) -> list[_Leg]:
        found = [
            leg
            for leg in self._legs.values()
            if leg.size != _ZERO and (symbol is None or leg.symbol == symbol)
        ]
        return sorted(found, key=lambda leg: (leg.symbol, leg.side))

    def positions(self, symbol: str | None = None) -> list[FuturesPosition]:
        return [self._as_position(leg) for leg in self.legs(symbol)]

    def net_size(self, symbol: str) -> Decimal:
        """Net signed size of the symbol (both legs in hedge mode)."""
        return sum((leg.size for leg in self.legs(symbol)), _ZERO)

    def equity(self, marks: Mapping[str, Decimal]) -> Decimal:
        total = self._wallet.balance(self._quote).total
        for leg in self.legs():
            mark = marks.get(leg.symbol)
            if mark is not None:
                total += unrealised_pnl(self._as_position(leg), mark)
        return total

    def record_mark(self, symbol: str, mark: Decimal) -> None:
        """The latest mark of `symbol`: the cross legs of every symbol are valued at these."""
        self._info(symbol)
        self._marks[symbol] = mark

    def marks(self) -> dict[str, Decimal]:
        return dict(self._marks)

    def held_symbols(self) -> list[str]:
        return sorted({leg.symbol for leg in self.legs()})

    def _cross_balance(self) -> Decimal:
        """The cross wallet balance: the wallet less the margin locked in isolated legs."""
        isolated = sum(
            (
                leg.margin
                for leg in self.legs()
                if self.margin_mode(leg.symbol) is MarginMode.ISOLATED
            ),
            _ZERO,
        )
        return self._wallet.balance(self._quote).total - isolated

    def _cross_other(self, symbol: str) -> tuple[Decimal, Decimal]:
        """TMM1 and UPNL1: the maintenance margin and unrealised P&L of the cross legs of the
        symbols other than `symbol`, at their latest marks (their entry price when unseen)."""
        tmm = _ZERO
        upnl = _ZERO
        for leg in self.legs():
            if leg.symbol == symbol or self.margin_mode(leg.symbol) is not MarginMode.CROSS:
                continue
            mark = self._marks.get(leg.symbol, leg.entry)
            tmm += maintenance_margin(self.table(leg.symbol), notional(leg.size, mark))
            upnl += unrealised_pnl(self._as_position(leg), mark)
        return tmm, upnl

    def views(self, symbol: str, mark: Decimal) -> list[PositionView]:
        table = self.table(symbol)
        legs = self.legs(symbol)
        positions = [self._as_position(leg) for leg in legs]
        isolated = self.margin_mode(symbol) is MarginMode.ISOLATED
        if not isolated and positions:
            other_tmm, other_upnl = self._cross_other(symbol)
            own_mm = sum(
                (maintenance_margin(table, notional(p.size, mark)) for p in positions), _ZERO
            )
            own_upnl = sum((unrealised_pnl(p, mark) for p in positions), _ZERO)
            balance = self._cross_balance()
            cross_lp = liquidation_price(
                table, positions, balance, MarginMode.CROSS, other_tmm, other_upnl
            )
            cross_ratio = margin_ratio(other_tmm + own_mm, balance + other_upnl + own_upnl)
        else:
            cross_lp = None
            cross_ratio = _ZERO
        views: list[PositionView] = []
        for leg, position in zip(legs, positions, strict=True):
            upnl = unrealised_pnl(position, mark)
            if isolated:
                lp = liquidation_price(table, [position], leg.margin, MarginMode.ISOLATED)
                mm = maintenance_margin(table, notional(leg.size, mark))
                ratio = margin_ratio(mm, leg.margin + upnl)
            else:
                lp = cross_lp
                ratio = cross_ratio
            views.append(
                PositionView(
                    symbol=symbol,
                    side=leg.side,
                    size=leg.size,
                    entry=leg.entry,
                    mark=mark,
                    unrealised=upnl,
                    liquidation_price=lp,
                    margin_ratio=ratio,
                    leverage=self.leverage(symbol),
                    margin=leg.margin if isolated else _ZERO,
                )
            )
        return views

    def _as_position(self, leg: _Leg) -> FuturesPosition:
        isolated = self.margin_mode(leg.symbol) is MarginMode.ISOLATED
        return FuturesPosition(
            symbol=leg.symbol,
            side=leg.side,
            size=leg.size,
            entry_price=leg.entry,
            isolated_margin=leg.margin if isolated else _ZERO,
        )

    def _open_notional(self, symbol: str) -> Decimal:
        return sum((notional(leg.size, leg.entry) for leg in self.legs(symbol)), _ZERO)

    def _leg(self, symbol: str, side: PositionSide) -> _Leg:
        key = (symbol, side)
        leg = self._legs.get(key)
        if leg is None:
            leg = _Leg(symbol, side)
            self._legs[key] = leg
        return leg

    def _leg_side(self, symbol: str, position_side: str) -> PositionSide:
        try:
            side = PositionSide(position_side)
        except ValueError:
            raise shape_error(
                "position_side", f"position_side must be BOTH, LONG or SHORT, got {position_side!r}"
            ) from None
        if self._position_mode is PositionMode.ONE_WAY and side is not PositionSide.BOTH:
            raise _pos_error(
                symbol, "one-way mode takes position_side BOTH; hedge mode has LONG and SHORT"
            )
        if self._position_mode is PositionMode.HEDGE and side is PositionSide.BOTH:
            raise _pos_error(symbol, "hedge mode needs position_side LONG or SHORT")
        return side

    def _check_leg_direction(
        self, symbol: str, side: PositionSide, order_side: Side, size: Decimal, qty: Decimal
    ) -> None:
        """A hedge leg is only closed by the opposite side: it cannot flip past zero."""
        closing = (side is PositionSide.LONG and order_side is Side.SELL) or (
            side is PositionSide.SHORT and order_side is Side.BUY
        )
        if closing and qty > abs(size):
            raise _pos_error(
                symbol,
                f"the {side} leg holds {fmt_decimal(abs(size))}; a {order_side} cannot close "
                "more than that in hedge mode",
            )

    # --- orders --------------------------------------------------------------------------

    def open_orders(self, symbol: str | None = None) -> list[Order]:
        return [o for _, o in sorted(self._open.items()) if symbol is None or o.symbol == symbol]

    def order(self, order_id: int) -> Order:
        order = self._orders.get(order_id)
        if order is None:
            raise order_not_found_error(order_id)
        return order

    def history(self) -> list[Order]:
        return [o for _, o in sorted(self._orders.items()) if o.order_id not in self._open]

    def fills(self) -> list[Fill]:
        return list(self._fills)

    def place(self, req: OrderRequest, ref_price: Decimal, now: int) -> Order:
        info = self._info(req.symbol)
        if req.quote_order_qty is not None:
            raise shape_error(
                "quote_order_qty", "futures orders take quantity, not quote_order_qty"
            )
        validate_order(req, info, ref_price)
        side = self._leg_side(req.symbol, req.position_side)
        leg = self._leg(req.symbol, side)
        if req.close_position:
            quantity = self._check_close_position(req, leg)
        else:
            quantity = req.quantity if req.quantity is not None else _ZERO
            if req.reduce_only:
                reduce_only_quantity(leg.size, req.side, quantity)
            else:
                self._check_leg_direction(req.symbol, side, req.side, leg.size, quantity)
        self._check_attached(req)
        expiry = None if req.good_till_date is None else good_till_date_ms(req.good_till_date, now)
        reducing = _reducing_part(leg.size, req.side, quantity)
        opening = quantity - reducing
        price = _margin_price(req, ref_price)
        if opening > _ZERO:
            new_size = leg.size + _sign(req.side) * quantity
            check_leverage(
                self.table(req.symbol), self.leverage(req.symbol), notional(new_size, price)
            )
        lock = _ZERO
        if opening > _ZERO:
            lock = initial_margin(opening * price, self.leverage(req.symbol))
        if lock > _ZERO:
            self._wallet.lock(self._quote, lock)
        order = self._store(req, quantity, lock, now, expiry)
        if req.attached_take_profit is not None or req.attached_stop_loss is not None:
            self._attached[order.order_id] = (req.attached_take_profit, req.attached_stop_loss)
        return order

    def _check_close_position(self, req: OrderRequest, leg: _Leg) -> Decimal:
        """closePosition: the side must close the leg (hedge: SELL on LONG, BUY on SHORT), and
        the leg must be open. The quantity is the whole leg, now and again at the trigger."""
        if self._position_mode is PositionMode.HEDGE and (
            (req.side is Side.BUY and leg.side is PositionSide.LONG)
            or (req.side is Side.SELL and leg.side is PositionSide.SHORT)
        ):
            raise futures_error(
                FuturesErrorCode.CLOSE_POSITION,
                "closePosition in hedge mode: a BUY closes a SHORT and a SELL closes a LONG.",
                f"send {req.side} with positionSide "
                f"{PositionSide.SHORT if req.side is Side.BUY else PositionSide.LONG}",
                "positionSide",
            )
        if leg.size == _ZERO or not reduce_only_survives(leg.size, req.side):
            raise futures_error(
                FuturesErrorCode.CLOSE_POSITION,
                f"closePosition needs an open {leg.side} position that a {req.side} closes.",
                "open a position first, or send the side that reduces it",
                "closePosition",
            )
        return abs(leg.size)

    def _check_attached(self, req: OrderRequest) -> None:
        if req.attached_take_profit is None and req.attached_stop_loss is None:
            return
        if req.reduce_only or req.close_position:
            raise not_required_error(
                "takeProfit", "an attached take profit or stop loss needs an opening order"
            )

    def _store(
        self, req: OrderRequest, quantity: Decimal, lock: Decimal, now: int, expiry: int | None
    ) -> Order:
        order_id = self._next_order_id
        side = PositionSide(req.position_side)
        order = Order(
            order_id=order_id,
            client_order_id=req.client_order_id or f"f{order_id}",
            symbol=req.symbol,
            side=req.side,
            type=req.type,
            time_in_force=req.time_in_force,
            orig_qty=quantity,
            orig_quote_order_qty=None,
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
            reduce_only=req.reduce_only,
            position_side=side.value,
            trigger_price_type=self.trigger_price_type(req.symbol),
            close_position=req.close_position,
            good_till_date=expiry,
        )
        self._next_order_id += 1
        self._orders[order_id] = order
        self._open[order_id] = order
        if lock > _ZERO:
            self._locks[order_id] = lock
        return order

    def preview_open(
        self, req: OrderRequest, ref_price: Decimal, marks: Mapping[str, Decimal]
    ) -> FuturesPreview | None:
        """The leverage and liquidation price an opening order would leave, at its fill price and
        the marks given (the order's symbol at `ref_price`). None for an order that only reduces
        the position. The leg is one-way or the order's own side; the other sides are not
        previewed."""
        side = self._leg_side(req.symbol, req.position_side)
        leg = self._leg(req.symbol, side)
        quantity = req.quantity if req.quantity is not None else _ZERO
        reducing = _reducing_part(leg.size, req.side, quantity)
        opening = quantity - reducing
        if opening <= _ZERO:
            return None
        price = _margin_price(req, ref_price)
        post_size = leg.size + _sign(req.side) * quantity
        if leg.size == _ZERO or reducing > _ZERO:
            post_entry = price
        else:
            post_entry = (abs(leg.size) * leg.entry + opening * price) / (abs(leg.size) + opening)
        isolated = self.margin_mode(req.symbol) is MarginMode.ISOLATED
        need = initial_margin(opening * price, self.leverage(req.symbol))
        margin = need if reducing > _ZERO else leg.margin + need
        balance = margin if isolated else self._wallet.balance(self._quote).total
        mode = MarginMode.ISOLATED if isolated else MarginMode.CROSS
        after = FuturesPosition(
            req.symbol,
            PositionSide.LONG if post_size > _ZERO else PositionSide.SHORT,
            post_size,
            post_entry,
            margin if isolated else _ZERO,
        )
        lp = liquidation_price(self.table(req.symbol), [after], balance, mode)
        gross = abs(post_size) * ref_price
        for other in self.legs():
            if other.symbol != req.symbol and other.size != _ZERO:
                gross += abs(other.size) * marks.get(other.symbol, other.entry)
        equity = self.equity(marks)
        leverage = gross / equity if equity > _ZERO else Decimal("Infinity")
        return FuturesPreview(leverage, lp)

    def place_oco(
        self, above: OrderRequest, below: OrderRequest, ref_price: Decimal, now: int
    ) -> tuple[Order, Order]:
        raise shape_error("type", "OCO orders are not available for futures yet (F26)")

    def place_list(
        self, working: OrderRequest, pending: Sequence[OrderRequest], ref_price: Decimal, now: int
    ) -> tuple[Order, ...]:
        raise shape_error("type", "OTO and OTOCO lists are not available for futures")

    def set_position_stops(
        self,
        symbol: str,
        position_side: PositionSide,
        take_profit: Decimal | None,
        stop_loss: Decimal | None,
        now: int,
    ) -> list[Order]:
        """A position's take profit and stop loss, placed now as closePosition orders. They replace
        every closing order open on this leg (an attached pair or an earlier position pair)."""
        self._info(symbol)
        if take_profit is None and stop_loss is None:
            raise shape_error("takeProfit", "give takeProfit or stopLoss, or both")
        leg = self._leg(symbol, position_side)
        if leg.size == _ZERO:
            raise futures_error(
                FuturesErrorCode.CLOSE_POSITION,
                f"No open {position_side} position on {symbol} to attach stops to.",
                "open the position first",
                "positionSide",
            )
        for old in self.open_orders(symbol):
            if old.close_position and old.position_side == position_side.value:
                self._finish(old, OrderStatus.CANCELED, now)
        close_side = Side.SELL if leg.size > _ZERO else Side.BUY
        return self._make_pair(
            symbol, close_side, position_side.value, take_profit, stop_loss, now, OrderSource.MANUAL
        )

    def _place_attached(self, parent: Order, now: int) -> None:
        """The take profit and stop loss of a filled order: closePosition orders on its leg."""
        take_profit, stop_loss = self._attached.pop(parent.order_id)
        leg = self._leg(parent.symbol, PositionSide(parent.position_side))
        if leg.size == _ZERO:
            return
        close_side = Side.SELL if parent.side is Side.BUY else Side.BUY
        self._make_pair(
            parent.symbol,
            close_side,
            parent.position_side,
            take_profit,
            stop_loss,
            now,
            parent.source,
            parent.source_id,
        )

    def _make_pair(
        self,
        symbol: str,
        close_side: Side,
        position_side: str,
        take_profit: Decimal | None,
        stop_loss: Decimal | None,
        now: int,
        source: OrderSource,
        source_id: str | None = None,
    ) -> list[Order]:
        """A take profit (TAKE_PROFIT_MARKET) and a stop loss (STOP_MARKET) that close the whole
        leg; each is linked to the other, so the first to trigger cancels the second."""
        size = abs(self._leg(symbol, PositionSide(position_side)).size)
        orders: list[Order] = []
        for order_type, price in (
            (OrderType.TAKE_PROFIT_MARKET, take_profit),
            (OrderType.STOP_MARKET, stop_loss),
        ):
            if price is None:
                continue
            req = OrderRequest(
                symbol=symbol,
                side=close_side,
                type=order_type,
                stop_price=price,
                close_position=True,
                position_side=position_side,
                source=source,
                source_id=source_id,
            )
            orders.append(self._store(req, size, _ZERO, now, None))
        if len(orders) == 2:
            first, second = orders
            first.link_id = second.order_id
            second.link_id = first.order_id
        return orders

    def take_activated(self) -> list[Order]:
        return []

    def cancel(self, order_id: int, now: int) -> Order:
        order = self._require_open(order_id)
        self._finish(order, OrderStatus.CANCELED, now)
        return order

    def expire(self, order_id: int, now: int) -> Order:
        order = self._require_open(order_id)
        self._finish(order, OrderStatus.EXPIRED, now)
        return order

    def mark_triggered(self, order_id: int, now: int) -> None:
        """A stop fired. A closePosition order takes the whole leg now (cancelled when the leg is
        gone), and its linked take profit or stop loss is cancelled."""
        order = self._require_open(order_id)
        self._fired.add(order_id)
        if order.close_position:
            self._size_close_position(order, now)
        if order.link_id is not None and order.order_id in self._open:
            sibling = self._open.get(order.link_id)
            if sibling is not None:
                self._finish(sibling, OrderStatus.CANCELED, now)

    def _size_close_position(self, order: Order, now: int) -> None:
        leg = self._leg(order.symbol, PositionSide(order.position_side))
        if not reduce_only_survives(leg.size, order.side):
            self._finish(order, OrderStatus.CANCELED, now)
            return
        order.orig_qty = abs(leg.size)

    def triggered_ids(self) -> frozenset[int]:
        """The open stop orders that already fired; the matcher must not fire them again."""
        return frozenset(i for i in self._fired if i in self._open)

    def drain_events(self) -> list[Event]:
        return []

    def _require_open(self, order_id: int) -> Order:
        order = self._orders.get(order_id)
        if order is None:
            raise order_not_found_error(order_id)
        if order_id not in self._open:
            raise order_not_open_error(order_id, str(order.status))
        return order

    def _finish(self, order: Order, status: OrderStatus, now: int) -> None:
        lock = self._locks.pop(order.order_id, _ZERO)
        if lock > _ZERO:
            self._wallet.unlock(self._quote, lock)
        order.status = status
        order.update_time = now
        self._open.pop(order.order_id, None)

    def _info(self, symbol: str) -> SymbolInfo:
        info = self._symbols.get(symbol)
        if info is None:
            raise unknown_symbol_error(symbol)
        return info

    # --- fills ---------------------------------------------------------------------------

    def apply_fill(
        self, order_id: int, price: Decimal, qty: Decimal, is_maker: bool, now: int
    ) -> Fill:
        order = self._require_open(order_id)
        _check_positive(price, "price")
        _check_positive(qty, "qty")
        remaining = order.orig_qty - order.executed_qty
        if qty > remaining:
            raise shape_error(
                "qty", f"qty {fmt_decimal(qty)} is more than {fmt_decimal(remaining)} left"
            )
        side = PositionSide(order.position_side)
        leg = self._leg(order.symbol, side)
        if order.reduce_only:
            if not reduce_only_survives(leg.size, order.side):
                raise futures_error(
                    FuturesErrorCode.REDUCE_ONLY_NO_POSITION,
                    "Reduce-only order has no position to reduce.",
                    "the position is gone or no longer on this side",
                    "reduce_only",
                )
            qty = min(qty, abs(leg.size))
        else:
            self._check_leg_direction(order.symbol, side, order.side, leg.size, qty)
        return self._execute(order, leg, price, qty, is_maker, now)

    def _execute(
        self, order: Order, leg: _Leg, price: Decimal, qty: Decimal, is_maker: bool, now: int
    ) -> Fill:
        sign = _sign(order.side)
        reducing = _reducing_part(leg.size, order.side, qty)
        opening = qty - reducing
        released = _ZERO
        realised = _ZERO
        if reducing > _ZERO:
            realised = _sign_of(leg.size) * reducing * (price - leg.entry)
            released = (
                leg.margin if reducing == abs(leg.size) else leg.margin * reducing / abs(leg.size)
            )
        lock_left = self._locks.get(order.order_id, _ZERO)
        done = order.executed_qty + qty == order.orig_qty
        order_release = (
            lock_left if done else lock_left * qty / (order.orig_qty - order.executed_qty)
        )
        rate = self._fees.maker if is_maker else self._fees.taker
        fee = _round_down(price * qty * rate)
        need = _ZERO
        if opening > _ZERO:
            need = initial_margin(opening * price, self.leverage(order.symbol))
            check_leverage(
                self.table(order.symbol),
                self.leverage(order.symbol),
                notional(leg.size + sign * qty, price),
            )
        free = self._wallet.balance(self._quote).free
        if free + order_release + released + realised - fee - need < _ZERO:
            raise insufficient_balance_error(
                self._quote, need + fee, free + order_release + released
            )
        # Every check has passed: only mutations follow.
        self._apply_leg(leg, sign * qty, price, reducing, opening, released, need)
        if order_release > _ZERO:
            self._wallet.unlock(self._quote, order_release)
        self._locks[order.order_id] = lock_left - order_release
        if released > _ZERO:
            self._wallet.unlock(self._quote, released)
        if realised != _ZERO:
            self._pay(realised, now, order.symbol, "realised_pnl")
        if fee > _ZERO:
            self._wallet.debit_free(self._quote, fee)
            self._ledger.append(LedgerRow(now, "fee", order.symbol, -fee))
        if need > _ZERO:
            self._wallet.lock(self._quote, need)
        return self._record_fill(order, price, qty, is_maker, fee, now)

    def _apply_leg(
        self,
        leg: _Leg,
        delta: Decimal,
        price: Decimal,
        reducing: Decimal,
        opening: Decimal,
        released: Decimal,
        need: Decimal,
    ) -> None:
        old = leg.size
        leg.margin -= released
        if opening == _ZERO:
            leg.size = old + delta
            if leg.size == _ZERO:
                leg.entry = _ZERO
                leg.margin = _ZERO
            return
        if old == _ZERO or reducing > _ZERO:
            leg.entry = price
        else:
            leg.entry = (abs(old) * leg.entry + opening * price) / (abs(old) + opening)
        leg.margin += need
        leg.size = old + delta

    def _record_fill(
        self, order: Order, price: Decimal, qty: Decimal, is_maker: bool, fee: Decimal, now: int
    ) -> Fill:
        order.executed_qty += qty
        order.cummulative_quote_qty += price * qty
        order.update_time = now
        fill = Fill(
            trade_id=self._next_trade_id,
            order_id=order.order_id,
            symbol=order.symbol,
            side=order.side,
            price=price,
            qty=qty,
            quote_qty=price * qty,
            commission=fee,
            commission_asset=self._quote,
            is_maker=is_maker,
            time=now,
        )
        self._next_trade_id += 1
        self._fills.append(fill)
        if order.executed_qty == order.orig_qty:
            self._finish(order, OrderStatus.FILLED, now)
            if order.order_id in self._attached:
                self._place_attached(order, now)
        else:
            order.status = OrderStatus.PARTIALLY_FILLED
        self._prune_reduce_only(order.symbol, now)
        return fill

    def _pay(self, amount: Decimal, now: int, symbol: str, kind: str) -> None:
        """Credit a gain or debit a loss from free funds; the caller has checked they suffice."""
        if amount > _ZERO:
            self._wallet.credit(self._quote, amount)
        else:
            self._wallet.debit_free(self._quote, -amount)
        self._ledger.append(LedgerRow(now, kind, symbol, amount))

    def _prune_reduce_only(self, symbol: str, now: int) -> None:
        """A resting reduce-only order is cancelled when its position is gone (or turned)."""
        for order in list(self._open.values()):
            if order.symbol != symbol or not (order.reduce_only or order.close_position):
                continue
            leg = self._leg(symbol, PositionSide(order.position_side))
            if not reduce_only_survives(leg.size, order.side):
                self._finish(order, OrderStatus.CANCELED, now)

    # --- funding and liquidation ---------------------------------------------------------

    def apply_funding(self, symbol: str, rate: Decimal, mark: Decimal, now: int) -> Decimal:
        """Charge or pay the funding of each open leg at its mark. Returns the net cash flow
        (negative when the account pays)."""
        return sum(self.apply_funding_by_leg(symbol, rate, mark, now), _ZERO)

    def apply_funding_by_leg(
        self, symbol: str, rate: Decimal, mark: Decimal, now: int
    ) -> list[Decimal]:
        """As apply_funding, with each leg's own cash flow: in hedge mode one leg can pay while
        the other receives, and the totals of paid and received must keep both."""
        flows: list[Decimal] = []
        for leg in self.legs(symbol):
            cash = funding_cash_flow(leg.size, mark, rate)
            flows.append(cash)
            self._fund(leg, cash, now)
        return flows

    def _fund(self, leg: _Leg, cash: Decimal, now: int) -> None:
        if cash == _ZERO:
            return
        isolated = self.margin_mode(leg.symbol) is MarginMode.ISOLATED
        if cash > _ZERO:
            self._wallet.credit(self._quote, cash)
            if isolated:
                self._wallet.lock(self._quote, cash)
                leg.margin += cash
        elif isolated:
            taken = min(-cash, leg.margin)
            if taken > _ZERO:
                self._wallet.debit_locked(self._quote, taken)
                leg.margin -= taken
            self._short(-cash - taken, now, leg.symbol)
        else:
            taken = min(-cash, self._wallet.balance(self._quote).free)
            if taken > _ZERO:
                self._wallet.debit_free(self._quote, taken)
            self._short(-cash - taken, now, leg.symbol)
        self._ledger.append(LedgerRow(now, "funding", leg.symbol, cash))

    def _short(self, amount: Decimal, now: int, symbol: str) -> None:
        if amount > _ZERO:
            self._bad_debt += amount
            self._ledger.append(LedgerRow(now, "bad_debt", symbol, -amount))

    def locked_by_asset(self) -> dict[str, Decimal]:
        """The margin locked in the quote asset, the only asset futures locks (spot's shape)."""
        return {self._quote: self._wallet.balance(self._quote).locked}

    def liquidation_candidates(
        self, symbol: str, mark_high: Decimal, mark_low: Decimal
    ) -> list[PositionSide]:
        """The legs that check_liquidation would close on this mark range (no change made)."""
        return [leg.side for leg, _ in self._triggered(symbol, mark_high, mark_low)]

    def check_liquidation(
        self, symbol: str, mark_high: Decimal, mark_low: Decimal, now: int
    ) -> list[Liquidation]:
        """Close the legs the mark candle reached: a long when its low goes down to the
        liquidation price, a short when its high goes up to it. The worse one (furthest past
        its price) closes first; the cross price is recomputed after each close."""
        table = self.table(symbol)
        found: list[tuple[Decimal, _Leg, Decimal]] = []
        for leg, lp in self._triggered(symbol, mark_high, mark_low):
            past = (lp - mark_low) if leg.size > _ZERO else (mark_high - lp)
            found.append((past, leg, lp))
        found.sort(key=lambda row: (-row[0], row[1].side))
        events: list[Liquidation] = []
        for _, leg, lp in found:
            if leg.size != _ZERO:
                events.append(self._liquidate(leg, lp, table, now))
        return events

    def _triggered(self, symbol: str, high: Decimal, low: Decimal) -> list[tuple[_Leg, Decimal]]:
        table = self.table(symbol)
        legs = self.legs(symbol)
        if not legs:
            return []
        if self.margin_mode(symbol) is MarginMode.ISOLATED:
            hits: list[tuple[_Leg, Decimal]] = []
            for leg in legs:
                lp = liquidation_price(
                    table, [self._as_position(leg)], leg.margin, MarginMode.ISOLATED
                )
                if lp is not None and _hits(leg.size, lp, high, low):
                    hits.append((leg, lp))
            return hits
        positions = [self._as_position(leg) for leg in legs]
        other_tmm, other_upnl = self._cross_other(symbol)
        lp = liquidation_price(
            table, positions, self._cross_balance(), MarginMode.CROSS, other_tmm, other_upnl
        )
        if lp is None:
            return []
        net = sum((leg.size for leg in legs), _ZERO)
        return [(leg, lp) for leg in legs if _hits(net, lp, high, low)]

    def _liquidate(self, leg: _Leg, lp: Decimal, table: BracketTable, now: int) -> Liquidation:
        symbol = leg.symbol
        isolated = self.margin_mode(symbol) is MarginMode.ISOLATED
        balance = leg.margin if isolated else self._wallet.balance(self._quote).total
        settlement = settle_liquidation(
            table,
            self._as_position(leg),
            lp,
            MarginMode.ISOLATED if isolated else MarginMode.CROSS,
            balance,
        )
        for order in list(self._open.values()):
            if order.symbol == symbol:
                self._finish(order, OrderStatus.CANCELED, now)
        bad = _ZERO
        if isolated:
            if leg.margin > _ZERO:
                self._wallet.debit_locked(self._quote, leg.margin)
            if settlement.margin_left > _ZERO:
                self._wallet.credit(self._quote, settlement.margin_left)
            bad = max(-settlement.margin_left, _ZERO)
        else:
            if leg.margin > _ZERO:
                self._wallet.unlock(self._quote, leg.margin)
            free = self._wallet.balance(self._quote).free
            if settlement.realised_pnl > _ZERO:
                self._wallet.credit(self._quote, settlement.realised_pnl)
            elif settlement.realised_pnl < _ZERO:
                taken = min(-settlement.realised_pnl, free)
                if taken > _ZERO:
                    self._wallet.debit_free(self._quote, taken)
                bad = -settlement.realised_pnl - taken
        if bad > _ZERO:
            self._bad_debt += bad
            self._ledger.append(LedgerRow(now, "bad_debt", symbol, -bad))
        size = leg.size
        leg.size = _ZERO
        leg.entry = _ZERO
        leg.margin = _ZERO
        self._ledger.append(LedgerRow(now, "liquidation", symbol, settlement.realised_pnl))
        if settlement.clearance_fee > _ZERO:
            self._ledger.append(
                LedgerRow(now, "liquidation_fee", symbol, -settlement.clearance_fee)
            )
        event = Liquidation(
            now, symbol, leg.side, size, lp, settlement.realised_pnl, settlement.clearance_fee, bad
        )
        self._liquidations.append(event)
        return event
