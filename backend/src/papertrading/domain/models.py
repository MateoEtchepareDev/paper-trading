from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from papertrading.domain.errors import not_required_error, shape_error


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    LIMIT_MAKER = "LIMIT_MAKER"
    STOP_LOSS = "STOP_LOSS"
    STOP_LOSS_LIMIT = "STOP_LOSS_LIMIT"
    TAKE_PROFIT = "TAKE_PROFIT"
    TAKE_PROFIT_LIMIT = "TAKE_PROFIT_LIMIT"
    STOP_MARKET = "STOP_MARKET"  # F26 futures only
    TAKE_PROFIT_MARKET = "TAKE_PROFIT_MARKET"  # F26 futures only


class TimeInForce(StrEnum):
    GTC = "GTC"
    IOC = "IOC"
    FOK = "FOK"
    GTD = "GTD"  # F26 futures only: expires at good_till_date


class OrderStatus(StrEnum):
    NEW = "NEW"
    PENDING_NEW = "PENDING_NEW"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class OrderSource(StrEnum):
    MANUAL = "manual"
    LLM = "llm"
    STRATEGY = "strategy"
    BOT = "bot"
    AGENT = "agent"
    ALGO = "algo"  # F26 B1: a child order of a TWAP or VP algo order (source_id = algo id)


LIMIT_TYPES: frozenset[OrderType] = frozenset(
    {
        OrderType.LIMIT,
        OrderType.LIMIT_MAKER,
        OrderType.STOP_LOSS_LIMIT,
        OrderType.TAKE_PROFIT_LIMIT,
    }
)
STOP_TYPES: frozenset[OrderType] = frozenset(
    {
        OrderType.STOP_LOSS,
        OrderType.STOP_LOSS_LIMIT,
        OrderType.TAKE_PROFIT,
        OrderType.TAKE_PROFIT_LIMIT,
        OrderType.TAKE_PROFIT_MARKET,
        OrderType.STOP_MARKET,
    }
)
MARKET_STOP_TYPES: frozenset[OrderType] = frozenset(
    {
        OrderType.STOP_LOSS,
        OrderType.TAKE_PROFIT,
        OrderType.STOP_MARKET,
        OrderType.TAKE_PROFIT_MARKET,
    }
)
# Stops that trigger when the price falls to them (a SELL stop-loss, a BUY stop).
STOP_LOSS_SIDE_TYPES: frozenset[OrderType] = frozenset(
    {OrderType.STOP_LOSS, OrderType.STOP_LOSS_LIMIT, OrderType.STOP_MARKET}
)
FUTURES_ONLY_TYPES: frozenset[OrderType] = frozenset(
    {OrderType.STOP_MARKET, OrderType.TAKE_PROFIT_MARKET}
)
CLOSE_POSITION_TYPES: frozenset[OrderType] = FUTURES_ONLY_TYPES
MIN_TRAILING_DELTA = 10
MAX_TRAILING_DELTA = 2000

_ALLOWED: dict[OrderType, frozenset[str]] = {
    OrderType.MARKET: frozenset({"quantity", "quote_order_qty"}),
    OrderType.LIMIT: frozenset({"quantity", "price", "time_in_force", "good_till_date"}),
    OrderType.LIMIT_MAKER: frozenset({"quantity", "price"}),
    OrderType.STOP_LOSS: frozenset({"quantity", "stop_price", "trailing_delta"}),
    OrderType.TAKE_PROFIT: frozenset({"quantity", "stop_price", "trailing_delta"}),
    OrderType.STOP_LOSS_LIMIT: frozenset(
        {"quantity", "price", "time_in_force", "stop_price", "trailing_delta", "good_till_date"}
    ),
    OrderType.TAKE_PROFIT_LIMIT: frozenset(
        {"quantity", "price", "time_in_force", "stop_price", "trailing_delta", "good_till_date"}
    ),
    OrderType.STOP_MARKET: frozenset(
        {"quantity", "stop_price", "trailing_delta", "close_position"}
    ),
    OrderType.TAKE_PROFIT_MARKET: frozenset({"quantity", "stop_price", "close_position"}),
}
_REQUIRED: dict[OrderType, tuple[str, ...]] = {
    OrderType.MARKET: (),
    OrderType.LIMIT: ("quantity", "price", "time_in_force"),
    OrderType.LIMIT_MAKER: ("quantity", "price"),
    OrderType.STOP_LOSS: ("quantity",),
    OrderType.TAKE_PROFIT: ("quantity",),
    OrderType.STOP_LOSS_LIMIT: ("quantity", "price", "time_in_force"),
    OrderType.TAKE_PROFIT_LIMIT: ("quantity", "price", "time_in_force"),
    OrderType.STOP_MARKET: (),
    OrderType.TAKE_PROFIT_MARKET: (),
}


@dataclass(frozen=True, slots=True)
class Candle:
    t: int
    o: float
    h: float
    l: float  # noqa: E741 - OHLCV name from the spec
    c: float
    v: float


@dataclass(frozen=True, slots=True)
class OrderRequest:
    symbol: str
    side: Side
    type: OrderType
    quantity: Decimal | None = None
    quote_order_qty: Decimal | None = None
    price: Decimal | None = None
    stop_price: Decimal | None = None
    trailing_delta: int | None = None
    time_in_force: TimeInForce | None = None
    client_order_id: str | None = None
    source: OrderSource = OrderSource.LLM
    source_id: str | None = None
    reduce_only: bool = False  # F25 futures: may only shrink a position
    position_side: str = "BOTH"  # F25 futures: BOTH in one-way mode, LONG or SHORT in hedge
    close_position: bool = False  # F26 futures: closes the whole position when it triggers
    good_till_date: int | None = None  # F26 futures: GTD expiry in ms, as sent
    attached_take_profit: Decimal | None = None  # F26: TP placed when this order fills
    attached_stop_loss: Decimal | None = None  # F26: SL placed when this order fills

    def __post_init__(self) -> None:
        for name, value in (
            ("quantity", self.quantity),
            ("quote_order_qty", self.quote_order_qty),
            ("price", self.price),
            ("stop_price", self.stop_price),
            ("attached_take_profit", self.attached_take_profit),
            ("attached_stop_loss", self.attached_stop_loss),
        ):
            if value is None:
                continue
            if not isinstance(value, Decimal):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise shape_error(name, f"{name} must be a Decimal, got {type(value).__name__}")
            if value <= 0:
                raise shape_error(name, f"{name} must be greater than 0")
        if self.trailing_delta is not None and not (
            MIN_TRAILING_DELTA <= self.trailing_delta <= MAX_TRAILING_DELTA
        ):
            raise shape_error(
                "trailing_delta",
                f"trailing_delta must be {MIN_TRAILING_DELTA} to {MAX_TRAILING_DELTA} basis points",
            )
        _check_shape(self)


@dataclass(slots=True)
class Order:
    order_id: int
    client_order_id: str
    symbol: str
    side: Side
    type: OrderType
    time_in_force: TimeInForce | None
    orig_qty: Decimal
    orig_quote_order_qty: Decimal | None
    price: Decimal | None
    stop_price: Decimal | None
    trailing_delta: int | None
    status: OrderStatus
    executed_qty: Decimal
    cummulative_quote_qty: Decimal
    time: int
    update_time: int
    source: OrderSource
    source_id: str | None
    order_list_id: int = -1
    reduce_only: bool = False  # F25 futures
    position_side: str = "BOTH"  # F25 futures
    trigger_price_type: str = "LAST"  # F25 futures: a stop triggers on LAST or MARK
    close_position: bool = False  # F26 futures
    good_till_date: int | None = None  # F26 futures: GTD expiry in ms
    link_id: int | None = None  # F26 futures: the other leg of an attached TP/SL pair


@dataclass(frozen=True, slots=True)
class Fill:
    trade_id: int
    order_id: int
    symbol: str
    side: Side
    price: Decimal
    qty: Decimal
    quote_qty: Decimal
    commission: Decimal
    commission_asset: str
    is_maker: bool
    time: int


@dataclass(frozen=True, slots=True)
class Balance:
    asset: str
    free: Decimal
    locked: Decimal

    @property
    def total(self) -> Decimal:
        return self.free + self.locked


def _check_shape(req: OrderRequest) -> None:
    present = {
        "quantity": req.quantity is not None,
        "quote_order_qty": req.quote_order_qty is not None,
        "price": req.price is not None,
        "stop_price": req.stop_price is not None,
        "trailing_delta": req.trailing_delta is not None,
        "time_in_force": req.time_in_force is not None,
        "good_till_date": req.good_till_date is not None,
        "close_position": req.close_position,
    }
    for name in _REQUIRED[req.type]:
        if not present[name]:
            raise shape_error(name, f"{req.type} requires {name}")
    for name, is_set in present.items():
        if is_set and name not in _ALLOWED[req.type]:
            binance = _BINANCE_NAMES.get(name, name)
            raise not_required_error(binance, f"{req.type} does not take {name}")
    if req.type is OrderType.MARKET:
        _check_market_quantity(present)
    if req.type in CLOSE_POSITION_TYPES:
        _check_close_position(req, present)
    if req.type in STOP_TYPES:
        _check_stop_trigger(req.type, present)
    _check_good_till_date(req, present)


_BINANCE_NAMES = {
    "good_till_date": "goodTillDate",
    "close_position": "closePosition",
}


def _check_close_position(req: OrderRequest, present: dict[str, bool]) -> None:
    if not req.close_position:
        if not present["quantity"]:
            raise shape_error("quantity", f"{req.type} needs quantity or closePosition=true")
        return
    if present["quantity"]:
        raise not_required_error("quantity", "quantity must not be sent with closePosition=true")
    if req.reduce_only:
        raise not_required_error("reduceOnly", "reduceOnly must not be sent with closePosition")
    if req.trailing_delta is not None:
        raise not_required_error("closePosition", "closePosition does not take a trailing stop")
    if req.stop_price is None:
        raise shape_error("stopPrice", "closePosition needs stopPrice")


def _check_good_till_date(req: OrderRequest, present: dict[str, bool]) -> None:
    if req.time_in_force is TimeInForce.GTD and req.good_till_date is None:
        raise shape_error("goodTillDate", "timeInForce GTD needs goodTillDate")
    if req.good_till_date is not None and req.time_in_force is not TimeInForce.GTD:
        raise not_required_error("goodTillDate", "goodTillDate needs timeInForce GTD")


def _check_market_quantity(present: dict[str, bool]) -> None:
    if not (present["quantity"] or present["quote_order_qty"]):
        raise shape_error("quantity", "MARKET needs quantity or quote_order_qty")
    if present["quantity"] and present["quote_order_qty"]:
        raise not_required_error(
            "quote_order_qty", "MARKET takes quantity or quote_order_qty, not both"
        )


def _check_stop_trigger(order_type: OrderType, present: dict[str, bool]) -> None:
    if not (present["stop_price"] or present["trailing_delta"]):
        raise shape_error("stop_price", f"{order_type} needs stop_price or trailing_delta")
