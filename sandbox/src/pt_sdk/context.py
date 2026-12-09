"""Context for on_candle: market arrays, portfolio view, order helpers and sizing."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal
from typing import Any

import numpy as np
import pandas as pd

MAX_LOG_LINES = 200
QUOTE_DECIMALS = 8
_LIMIT_TYPES = frozenset({"LIMIT", "STOP_LOSS_LIMIT", "TAKE_PROFIT_LIMIT"})
_FLOAT_FIELDS = ("position", "cash", "equity")
_POSITION_FIELDS = (
    "side",
    "entry",
    "unrealised_pnl",
    "liquidation_price",
    "margin_ratio",
    "leverage",
)


class Position(float):
    """ctx.position: the signed size (spot: the base held, never negative). It is still a float,
    so `ctx.position > 0` works as before; futures fields are attributes: side ("LONG", "SHORT"
    or None when flat or hedged), entry, unrealised_pnl, liquidation_price, margin_ratio and
    leverage. Spot and flat positions have None in them."""

    side: str | None
    entry: float | None
    unrealised_pnl: float | None
    liquidation_price: float | None
    margin_ratio: float | None
    leverage: int | None


def _position_value(portfolio: Mapping[str, Any]) -> Position:
    size = float(portfolio.get(_FLOAT_FIELDS[0], 0.0))
    value = Position(size)
    for name in _POSITION_FIELDS:
        setattr(value, name, None)
    legs = _futures_legs(portfolio)
    if len(legs) == 1:
        leg = legs[0]
        value.side = _side_name(float(leg["size"]))
        for name in _POSITION_FIELDS[1:]:
            setattr(value, name, _optional_float(leg.get(name)))
        value.leverage = int(leg["leverage"])
    elif size > 0:
        value.side = "LONG"
    return value


def _side_name(size: float) -> str | None:
    if size > 0:
        return "LONG"
    return "SHORT" if size < 0 else None


def _futures_legs(portfolio: Mapping[str, Any]) -> list[dict[str, Any]]:
    futures = portfolio.get("futures")
    if not isinstance(futures, Mapping):
        return []
    return [dict(leg) for leg in futures.get("positions", [])]


def _optional_float(value: object) -> float | None:
    return None if value is None else float(str(value))


class StrategyError(Exception):
    """A strategy mistake. The runner turns it into an error reply with the strategy line."""

    def __init__(
        self, code: str, message: str, hint: str | None = None, line: int | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.line = line


@dataclass(frozen=True, slots=True)
class Symbol:
    base: str
    quote: str
    tick: Decimal
    step: Decimal
    min_qty: Decimal
    min_notional: Decimal

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Symbol":
        return cls(
            base=str(data.get("base", "")),
            quote=str(data.get("quote", "")),
            tick=_dec(data.get("tick", "0")),
            step=_dec(data.get("step", "0")),
            min_qty=_dec(data.get("min_qty", "0")),
            min_notional=_dec(data.get("min_notional", "0")),
        )


@dataclass(frozen=True, slots=True)
class Bars:
    time: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray


@dataclass(slots=True)
class Session:
    """State that lives for one run: the user's dict, the intents and logs to send."""

    state: dict[str, Any] = field(default_factory=dict)
    intents: list[dict[str, Any]] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    log_count: int = 0
    local_ids: set[str] = field(default_factory=set)
    next_local: int = 1


def _dec(value: object) -> Decimal:
    return Decimal(str(value))


def _text(value: Decimal) -> str:
    return format(value, "f")


def _floor_to(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _ceil_to(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def _order_type(
    *,
    price: float | None,
    stop: float | None,
    take_profit: float | None,
    trailing: int | None,
    maker: bool,
) -> str:
    if maker:
        return "LIMIT_MAKER"
    if take_profit is not None:
        return "TAKE_PROFIT_LIMIT" if price is not None else "TAKE_PROFIT"
    if stop is not None or trailing is not None:
        return "STOP_LOSS_LIMIT" if price is not None else "STOP_LOSS"
    if price is not None:
        return "LIMIT"
    return "MARKET"


def _client_matches(client_id: str, local_id: str) -> bool:
    return client_id == local_id or client_id.startswith(f"{local_id}-")


def _check_maker(
    maker: bool,
    price: float | None,
    stop: float | None,
    take_profit: float | None,
    trailing: int | None,
) -> None:
    if not maker:
        return
    if price is None:
        raise StrategyError("order_args", "maker=True needs price=", "add price=<limit>")
    if stop is not None or take_profit is not None or trailing is not None:
        raise StrategyError(
            "order_args",
            "maker=True only works with price= alone",
            "remove stop=, take_profit= and trailing=; place the exit as a separate order",
        )


def _check_tif(kind: str, tif: str | None) -> None:
    if tif is None or kind in _LIMIT_TYPES:
        return
    if kind == "LIMIT_MAKER":
        raise StrategyError(
            "order_args",
            "LIMIT_MAKER (maker=True) takes no tif=",
            "remove tif=; a maker order rests until filled or cancelled",
        )
    raise StrategyError(
        "order_args",
        f"tif= does not apply to a {kind} order",
        "tif= works with price= on a limit or stop-limit order; remove tif=",
    )


class Context:
    time: int
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    position: Position
    position_free: float
    cash: float
    equity: float
    open_orders: list[dict[str, Any]]
    fills: list[dict[str, Any]]
    rejected: list[dict[str, Any]]
    symbol: Symbol
    state: dict[str, Any]

    def __init__(
        self,
        symbol: Symbol,
        bars: Bars,
        portfolio: Mapping[str, Any],
        session: Session,
    ) -> None:
        self.symbol = symbol
        self.time = int(bars.time[-1]) if bars.time.size else 0
        self.open = bars.open
        self.high = bars.high
        self.low = bars.low
        self.close = bars.close
        self.volume = bars.volume
        self._bars = bars
        self.position = _position_value(portfolio)
        self.position_free = float(portfolio.get("base_free", self.position))
        self._cancelled: set[Any] = set()
        self.cash = float(portfolio.get(_FLOAT_FIELDS[1], 0.0))
        self.equity = float(portfolio.get(_FLOAT_FIELDS[2], 0.0))
        self.open_orders = list(portfolio.get("open_orders", []))
        self.fills = list(portfolio.get("fills", []))
        self.rejected = list(portfolio.get("rejected", []))
        self._session = session
        self.state = session.state

    def df(self) -> pd.DataFrame:
        bars = self._bars
        index = pd.to_datetime(bars.time, unit="ms", utc=True)
        return pd.DataFrame(
            {
                "open": bars.open,
                "high": bars.high,
                "low": bars.low,
                "close": bars.close,
                "volume": bars.volume,
            },
            index=index,
        )

    def log(self, message: object) -> None:
        session = self._session
        session.log_count += 1
        if session.log_count <= MAX_LOG_LINES:
            session.logs.append(str(message))

    def buy(
        self,
        *,
        quantity: float | str | None = None,
        quote: float | str | None = None,
        percent: float | None = None,
        price: float | None = None,
        stop: float | None = None,
        take_profit: float | None = None,
        trailing: int | None = None,
        maker: bool = False,
        tif: str | None = None,
        reduce_only: bool = False,
        position_side: str | None = None,
    ) -> str:
        """Buy. In futures, a buy closes a short or opens a long. reduce_only=True only shrinks
        a position; position_side ("BOTH", "LONG" or "SHORT") is needed in hedge mode."""
        return self._place(
            "BUY",
            quantity,
            quote,
            percent,
            price,
            stop,
            take_profit,
            trailing,
            maker,
            tif,
            reduce_only,
            position_side,
        )

    def sell(
        self,
        *,
        quantity: float | str | None = None,
        quote: float | str | None = None,
        percent: float | None = None,
        price: float | None = None,
        stop: float | None = None,
        take_profit: float | None = None,
        trailing: int | None = None,
        maker: bool = False,
        tif: str | None = None,
        reduce_only: bool = False,
        position_side: str | None = None,
    ) -> str:
        """Sell. In futures, a sell closes a long or opens a short (see buy for reduce_only)."""
        return self._place(
            "SELL",
            quantity,
            quote,
            percent,
            price,
            stop,
            take_profit,
            trailing,
            maker,
            tif,
            reduce_only,
            position_side,
        )

    def cancel(self, order_id: str | int) -> None:
        key = str(order_id)
        engine_ids = self._engine_ids(key)
        if engine_ids:
            self._session.intents.extend({"cancel": engine_id} for engine_id in engine_ids)
            self._release([o for o in self.open_orders if o["order_id"] in engine_ids])
        elif key not in self._session.local_ids:
            self._session.intents.append({"cancel": order_id})

    def cancel_all(self) -> None:
        for order in self.open_orders:
            self._session.intents.append({"cancel": order["order_id"]})
        self._release(self.open_orders)

    def _release(self, orders: list[dict[str, Any]]) -> None:
        """Count funds of orders cancelled in this candle as free, so a new order can use them.

        OCO legs share one lock, so the free amounts are capped at the totals."""
        for order in orders:
            if order["order_id"] in self._cancelled:
                continue
            self._cancelled.add(order["order_id"])
            left = float(order.get("orig_qty", 0)) - float(order.get("executed_qty", 0))
            if str(order.get("side")) == "SELL":
                self.position_free = min(self.position, self.position_free + left)
            elif order.get("price") is not None:
                self.cash = min(self.equity, self.cash + left * float(order["price"]))

    def _engine_ids(self, local_id: str) -> list[Any]:
        """Engine ids of the open orders for a local id; an OCO pair has two legs."""
        return [
            order["order_id"]
            for order in self.open_orders
            if _client_matches(str(order.get("client_order_id", "")), local_id)
        ]

    def _place(
        self,
        side: str,
        quantity: float | str | None,
        quote: float | str | None,
        percent: float | None,
        price: float | None,
        stop: float | None,
        take_profit: float | None,
        trailing: int | None,
        maker: bool,
        tif: str | None,
        reduce_only: bool = False,
        position_side: str | None = None,
    ) -> str:
        _check_maker(maker, price, stop, take_profit, trailing)
        _check_one_size(quantity, quote, percent)
        if stop is not None and take_profit is not None:
            if reduce_only:
                raise StrategyError(
                    "order_args",
                    "reduce_only= is not available with stop= and take_profit= together",
                    "place the stop and the take-profit as separate reduce_only orders",
                )
            return self._place_oco(side, quantity, percent, price, stop, take_profit, trailing, tif)
        kind = _order_type(
            price=price, stop=stop, take_profit=take_profit, trailing=trailing, maker=maker
        )
        if trailing is not None and take_profit is not None:
            raise StrategyError(
                "order_args",
                "trailing= cannot be combined with take_profit=",
                "use trailing= with stop=, or take_profit= with stop= for an OCO pair",
            )
        if quote is not None and (side != "BUY" or kind != "MARKET"):
            raise StrategyError(
                "order_args",
                "quote= works only for market buys",
                "use quantity= or percent= for sells and for limit or stop orders",
            )
        _check_tif(kind, tif)
        local_id = self._new_local_id()
        intent: dict[str, Any] = {"side": side, "type": kind, "client_order_id": local_id}
        intent.update(_sizes(side, quantity, quote, percent, price, self))
        _add_prices(intent, price, stop, take_profit, trailing)
        if kind in _LIMIT_TYPES:
            intent["time_in_force"] = tif or "GTC"
        if reduce_only:
            intent["reduce_only"] = True
        if position_side is not None:
            intent["position_side"] = position_side
        self._session.intents.append(intent)
        return local_id

    def _place_oco(
        self,
        side: str,
        quantity: float | str | None,
        percent: float | None,
        price: float | None,
        stop: float | None,
        take_profit: float | None,
        trailing: int | None,
        tif: str | None,
    ) -> str:
        if trailing is not None:
            raise StrategyError(
                "order_args",
                "trailing= cannot be combined with stop= and take_profit=",
                "use one exit: stop= and take_profit= make an OCO pair, or use trailing= alone",
            )
        if tif is not None and price is None:
            raise StrategyError("order_args", "tif= applies only with price=", "remove tif=")
        assert stop is not None and take_profit is not None
        if side == "SELL" and take_profit <= stop:
            raise StrategyError(
                "order_args",
                f"for a sell OCO take_profit={take_profit} must be above stop={stop}",
                "swap the two prices: take_profit above the price, stop below it",
            )
        if side == "BUY" and take_profit >= stop:
            raise StrategyError(
                "order_args",
                f"for a buy OCO take_profit={take_profit} must be below stop={stop}",
                "swap the two prices: take_profit below the price, stop above it",
            )
        local_id = self._new_local_id()
        sizes = _sizes(side, quantity, None, percent, price, self)
        stop_leg: dict[str, Any] = {
            "side": side,
            "type": "STOP_LOSS_LIMIT" if price is not None else "STOP_LOSS",
            "client_order_id": f"{local_id}-stop",
            "stop_price": _text(_dec(stop)),
            **sizes,
        }
        if price is not None:
            stop_leg["price"] = _text(_dec(price))
            stop_leg["time_in_force"] = tif or "GTC"
        take_leg: dict[str, Any] = {
            "side": side,
            "type": "LIMIT_MAKER",
            "client_order_id": f"{local_id}-take",
            "price": _text(_dec(take_profit)),
            **sizes,
        }
        if side == "SELL":
            legs = {"above": take_leg, "below": stop_leg}
        else:
            legs = {"above": stop_leg, "below": take_leg}
        self._session.intents.append({"oco": legs})
        return local_id

    def _new_local_id(self) -> str:
        local_id = f"s{self._session.next_local}"
        self._session.next_local += 1
        self._session.local_ids.add(local_id)
        return local_id

    def _reference_price(self, price: float | None) -> Decimal:
        if price is not None:
            return _dec(price)
        return _dec(float(self.close[-1]))


def _check_one_size(quantity: object, quote: object, percent: object) -> None:
    given = [
        name
        for name, value in (("quantity", quantity), ("quote", quote), ("percent", percent))
        if value is not None
    ]
    if len(given) != 1:
        raise StrategyError(
            "order_args",
            f"order needs exactly one size, got {len(given)}",
            "ctx.buy/sell needs exactly one of quantity, quote, percent",
        )


def _check_base_minimum(ctx: "Context", qty: Decimal, price: float | None) -> None:
    symbol = ctx.symbol
    reference = ctx._reference_price(price)
    needed = symbol.min_qty
    if reference > 0 and symbol.min_notional > 0:
        needed = max(needed, _ceil_to(symbol.min_notional / reference, symbol.step))
    if qty < symbol.min_qty or (reference > 0 and qty * reference < symbol.min_notional):
        raise StrategyError(
            "order_args",
            f"quantity {_text(qty)} is below the symbol minimum",
            f"use at least {_text(needed)} {symbol.base} "
            f"(min_qty {_text(symbol.min_qty)}, min_notional {_text(symbol.min_notional)} "
            f"{symbol.quote})",
        )


def _sizes(
    side: str,
    quantity: float | str | None,
    quote: float | str | None,
    percent: float | None,
    price: float | None,
    ctx: Context,
) -> dict[str, str]:
    step = ctx.symbol.step
    if quote is not None:
        amount = _floor_to(_dec(quote), Decimal(10) ** -QUOTE_DECIMALS)
        if amount <= 0:
            raise StrategyError(
                "order_args", "quote must be greater than 0", "pass a positive quote="
            )
        if amount < ctx.symbol.min_notional:
            raise StrategyError(
                "order_args",
                f"quote {_text(amount)} is below min_notional",
                f"use at least {_text(ctx.symbol.min_notional)} {ctx.symbol.quote}",
            )
        return {"quote_order_qty": _text(amount)}
    if quantity is not None:
        qty = _dec(quantity)
        _check_base_minimum(ctx, qty, price)
        return {"quantity": _text(qty)}
    assert percent is not None
    if not 0 < percent <= 100:
        raise StrategyError(
            "order_args", f"percent={percent} is out of range", "use 0 < percent <= 100"
        )
    if side == "BUY":
        amount = _dec(ctx.cash) * _dec(percent) / Decimal(100)
        base_qty = _floor_to(amount / ctx._reference_price(price), step)
    else:
        base_qty = _floor_to(_dec(ctx.position_free) * _dec(percent) / Decimal(100), step)
    if base_qty <= 0:
        raise StrategyError(
            "order_args",
            f"percent={percent} rounds to zero quantity",
            "increase percent or cash, or check the symbol step",
        )
    _check_base_minimum(ctx, base_qty, price)
    return {"quantity": _text(base_qty)}


def _add_prices(
    intent: dict[str, Any],
    price: float | None,
    stop: float | None,
    take_profit: float | None,
    trailing: int | None,
) -> None:
    if price is not None:
        intent["price"] = _text(_dec(price))
    activation = take_profit if take_profit is not None else stop
    if activation is not None:
        intent["stop_price"] = _text(_dec(activation))
    if trailing is not None:
        intent["trailing_delta"] = int(trailing)
