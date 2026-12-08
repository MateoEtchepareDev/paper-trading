from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import cast

from papertrading.domain.engine.magnifier import resolve_pair
from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.errors import (
    DomainError,
    ErrorInfo,
    shape_error,
    unknown_symbol_error,
    would_take_error,
)
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.candle_matcher import CandleMatcher
from papertrading.domain.exchange.rules import validate_order, would_take
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import (
    Candle,
    Fill,
    Order,
    OrderRequest,
    OrderType,
    Side,
    TimeInForce,
)

_BPS = Decimal("10000")
_FIELDS = frozenset(
    {
        "symbol",
        "side",
        "type",
        "quantity",
        "quote_order_qty",
        "price",
        "stop_price",
        "trailing_delta",
        "time_in_force",
        "client_order_id",
    }
)


@dataclass(frozen=True, slots=True)
class EquityPoint:
    time: int
    equity: Decimal


@dataclass(frozen=True, slots=True)
class PortfolioView:
    time: int
    quote_free: Decimal
    base_total: Decimal
    base_free: Decimal
    equity: Decimal
    open_orders: list[Order]
    new_fills: list[Fill]
    rejected: list[ErrorInfo]


def _d(value: float) -> Decimal:
    return Decimal(str(value))


def _decimal(intent: Mapping[str, object], key: str) -> Decimal | None:
    raw = intent.get(key)
    if raw is None:
        return None
    try:
        value = Decimal(str(raw))
    except ArithmeticError:
        raise shape_error(key, f"{key} must be a number, got {raw!r}") from None
    if not value.is_finite():
        raise shape_error(key, f"{key} must be a finite number")
    return value


def _int(intent: Mapping[str, object], key: str) -> int | None:
    raw = intent.get(key)
    if raw is None:
        return None
    try:
        return int(str(raw))
    except ValueError:
        raise shape_error(key, f"{key} must be an integer, got {raw!r}") from None


def _text(intent: Mapping[str, object], key: str) -> str | None:
    raw = intent.get(key)
    return None if raw is None else str(raw)


def _enum[E: StrEnum](intent: Mapping[str, object], key: str, enum_cls: type[E]) -> E:
    raw = intent.get(key)
    if raw is None:
        raise shape_error(key, f"{key} is required")
    try:
        return enum_cls(str(raw))
    except ValueError:
        raise shape_error(key, f"{key} is not a valid value: {raw!r}") from None


def _optional_enum[E: StrEnum](
    intent: Mapping[str, object], key: str, enum_cls: type[E]
) -> E | None:
    if intent.get(key) is None:
        return None
    return _enum(intent, key, enum_cls)


def to_request(intent: Mapping[str, object], symbol: str) -> OrderRequest:
    for key in intent:
        if key not in _FIELDS:
            raise shape_error(key, f"{key} is not an order field")
    return OrderRequest(
        symbol=_text(intent, "symbol") or symbol,
        side=_enum(intent, "side", Side),
        type=_enum(intent, "type", OrderType),
        quantity=_decimal(intent, "quantity"),
        quote_order_qty=_decimal(intent, "quote_order_qty"),
        price=_decimal(intent, "price"),
        stop_price=_decimal(intent, "stop_price"),
        trailing_delta=_int(intent, "trailing_delta"),
        time_in_force=_optional_enum(intent, "time_in_force", TimeInForce),
        client_order_id=_text(intent, "client_order_id"),
    )


def _mapping(raw: object, key: str) -> Mapping[str, object]:
    if not isinstance(raw, Mapping):
        raise shape_error(key, f"{key} must be an intent mapping")
    return cast("Mapping[str, object]", raw)


def _order_id(raw: object) -> int:
    try:
        return int(str(raw))
    except ValueError:
        raise shape_error("cancel", f"cancel must be an order id, got {raw!r}") from None


def _symbol_info(symbols: Mapping[str, SymbolInfo], symbol: str) -> SymbolInfo:
    info = symbols.get(symbol)
    if info is None:
        raise unknown_symbol_error(symbol)
    return info


class Engine:
    def __init__(
        self,
        settings: BacktestSettings,
        symbols: Mapping[str, SymbolInfo],
        small_candles: Mapping[int, Sequence[Candle]] | None = None,
    ) -> None:
        """With `small_candles` (the bar magnifier, F23) an ambiguous pair is decided from the
        smaller candles of its run candle; without them the worse outcome is assumed."""
        self._settings = settings
        self._info = _symbol_info(symbols, settings.symbol)
        self.wallet = Wallet(settings.initial_balances)
        self.account = Account(self.wallet, symbols, settings.fees)
        self.matcher = CandleMatcher(
            self.account,
            settings,
            symbols,
            small_candles,
            resolve_pair if small_candles is not None else None,
        )
        self.equity_curve: list[EquityPoint] = []
        self.rejected: list[ErrorInfo] = []
        self.rejected_count = 0
        self._pending: list[ErrorInfo] = []

    def process(self, candle: Candle) -> PortfolioView:
        fills = self.matcher.on_candle(candle)
        for info in self.matcher.drain_errors():
            self._reject(info)
        base_balance = self.wallet.balance(self._info.base_asset)
        base = base_balance.total
        quote = self.wallet.balance(self._info.quote_asset)
        equity = quote.total + base * _d(candle.c)
        self.equity_curve.append(EquityPoint(candle.t, equity))
        view = PortfolioView(
            time=candle.t,
            quote_free=quote.free,
            base_total=base,
            base_free=base_balance.free,
            equity=equity,
            open_orders=self.account.open_orders(self._settings.symbol),
            new_fills=fills,
            rejected=self._pending,
        )
        self._pending = []
        return view

    def submit(self, intents: Sequence[Mapping[str, object]], candle: Candle) -> list[Order]:
        placed: list[Order] = []
        for intent in intents:
            try:
                placed.extend(self._apply_intent(intent, candle))
            except DomainError as exc:
                self._reject(exc.info)
        return placed

    def cancel(self, order_id: int, candle: Candle) -> None:
        self.account.cancel(order_id, candle.t)

    def _apply_intent(self, intent: Mapping[str, object], candle: Candle) -> list[Order]:
        if "cancel" in intent:
            self.cancel(_order_id(intent["cancel"]), candle)
            return []
        if "oco" in intent:
            return list(self._place_oco(intent["oco"], candle))
        return [self._place(to_request(intent, self._settings.symbol), candle)]

    def _place(self, req: OrderRequest, candle: Candle) -> Order:
        if req.symbol != self._settings.symbol:
            raise unknown_symbol_error(req.symbol)
        ref = _d(candle.c)
        if req.type is OrderType.LIMIT_MAKER:
            validate_order(req, self._info, ref)
            self._check_would_take(req, ref)
        return self.account.place(req, ref, candle.t)

    def _place_oco(self, legs: object, candle: Candle) -> tuple[Order, Order]:
        pair = _mapping(legs, "oco")
        if "above" not in pair or "below" not in pair:
            raise shape_error("oco", "oco needs an 'above' and a 'below' intent")
        above = to_request(_mapping(pair["above"], "above"), self._settings.symbol)
        below = to_request(_mapping(pair["below"], "below"), self._settings.symbol)
        if above.symbol != self._settings.symbol or below.symbol != self._settings.symbol:
            raise unknown_symbol_error(above.symbol)
        ref = _d(candle.c)
        if above.type is OrderType.LIMIT_MAKER:
            validate_order(above, self._info, ref)
            self._check_would_take(above, ref)
        return self.account.place_oco(above, below, ref, candle.t)

    def _check_would_take(self, req: OrderRequest, ref: Decimal) -> None:
        price = req.price
        if price is None:
            return
        spread = self._settings.half_spread_bps / _BPS
        bid = ref * (1 - spread)
        ask = ref * (1 + spread)
        if would_take(req, bid, ask):
            raise would_take_error(price, ask if req.side is Side.BUY else bid)

    def _reject(self, info: ErrorInfo) -> None:
        self.rejected.append(info)
        self._pending.append(info)
        self.rejected_count += 1
