from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import cast

from papertrading.domain.algo import request_from_mapping
from papertrading.domain.engine.algos import EngineAlgos
from papertrading.domain.engine.magnifier import resolve_pair
from papertrading.domain.engine.margin_sim import MarginSim
from papertrading.domain.engine.settings import BacktestSettings, FuturesRun
from papertrading.domain.errors import (
    DomainError,
    ErrorInfo,
    shape_error,
    unknown_symbol_error,
    would_take_error,
)
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.candle_matcher import CandleMatcher
from papertrading.domain.exchange.futures import check_activation
from papertrading.domain.exchange.futures_account import FuturesAccount, Liquidation, PositionView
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
_ZERO = Decimal("0")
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
        "reduce_only",
        "position_side",
        "close_position",
        "good_till_date",
        "attached_take_profit",
        "attached_stop_loss",
    }
)
_BOTH = "BOTH"
_MARGIN_NO_LIST = ("oco", "oto", "otoco", "algo")


@dataclass(frozen=True, slots=True)
class EquityPoint:
    time: int
    equity: Decimal


@dataclass(frozen=True, slots=True)
class FuturesView:
    """F25: the positions at this candle, its funding and the liquidations it caused."""

    positions: list[PositionView]
    funding: Decimal
    liquidations: list[Liquidation]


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
    futures: FuturesView | None = None


def _d(value: float) -> Decimal:
    return Decimal(str(value))


def _futures_account(
    settings: BacktestSettings, symbols: Mapping[str, SymbolInfo], quote_asset: str
) -> FuturesAccount:
    run = settings.futures
    if run is None:
        raise shape_error("market", "a futures account needs futures settings")
    account = FuturesAccount(
        symbols,
        run.brackets,
        settings.fees,
        quote_asset,
        settings.initial_balances.get(quote_asset, _ZERO),
        run.leverage,
        run.margin_mode,
        run.position_mode,
        run.trigger_price_type,
    )
    account.set_leverage(settings.symbol, run.leverage)
    return account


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
        reduce_only=_flag(intent, "reduce_only"),
        position_side=_text(intent, "position_side") or _BOTH,
        close_position=_flag(intent, "close_position"),
        good_till_date=_int(intent, "good_till_date"),
        attached_take_profit=_decimal(intent, "attached_take_profit"),
        attached_stop_loss=_decimal(intent, "attached_stop_loss"),
    )


def list_legs(
    kind: str, body: object, symbol: str
) -> tuple[OrderRequest, tuple[OrderRequest, ...]]:
    """The working order and the pending legs of an OTO (`{"working", "pending"}`) or an OTOCO
    (`{"working", "above", "below"}`) intent."""
    legs = _mapping(body, kind)
    names = ("pending",) if kind == "oto" else ("above", "below")
    for name in ("working", *names):
        if name not in legs:
            raise shape_error(kind, f"{kind} needs a '{name}' intent")
    working = to_request(_mapping(legs["working"], "working"), symbol)
    pending = tuple(to_request(_mapping(legs[name], name), symbol) for name in names)
    return working, pending


def _flag(intent: Mapping[str, object], key: str) -> bool:
    raw = intent.get(key)
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise shape_error(key, f"{key} must be true or false, got {raw!r}")
    return raw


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
        self.futures_account: FuturesAccount | None = None
        self.account: Account | FuturesAccount
        if settings.futures is None:
            self.account = Account(self.wallet, symbols, settings.fees)
        else:
            self.futures_account = _futures_account(settings, symbols, self._info.quote_asset)
            self.account = self.futures_account
            self.wallet = self.futures_account.wallet
        self.matcher = CandleMatcher(
            self.account,
            settings,
            symbols,
            small_candles,
            resolve_pair if small_candles is not None else None,
        )
        self.margin: MarginSim | None = (
            None if settings.margin is None else MarginSim(settings.margin, self._info.base_asset)
        )
        self._bnb_closes = settings.bnb_closes or None
        self._bnb_last: Decimal | None = None
        self.equity_curve: list[EquityPoint] = []
        self.rejected: list[ErrorInfo] = []
        self.rejected_count = 0
        self._pending: list[ErrorInfo] = []
        self._funding_index = 0
        self.funding_paid = _ZERO
        self.funding_received = _ZERO
        self.max_leverage_used = _ZERO
        self.mark_missing = 0
        self.algos = EngineAlgos(self._info, settings.half_spread_bps, settings.futures is not None)

    def _set_bnb_price(self, t: int) -> None:
        """The BNBUSDT close at candle `t`, or the last one seen, for BNB fees (F26). Before the
        first BNBUSDT candle the price is unknown, so the fee goes in the received asset."""
        if self._bnb_closes is None or not isinstance(self.account, Account):
            return
        self._bnb_last = self._bnb_closes.get(t, self._bnb_last)
        self.account.set_bnb_price(self._bnb_last)

    def process(self, candle: Candle) -> PortfolioView:
        if self.futures_account is not None and self._settings.futures is not None:
            return self._process_futures(candle, self.futures_account, self._settings.futures)
        self._set_bnb_price(candle.t)
        if self.margin is not None:
            self._margin_candle(candle)
        fills = self.matcher.on_candle(candle)
        for info in self.matcher.drain_errors():
            self._reject(info)
        self.algos.tick(candle, self)
        base_balance = self.wallet.balance(self._info.base_asset)
        base = base_balance.total
        quote = self.wallet.balance(self._info.quote_asset)
        equity = quote.total + base * _d(candle.c)
        if self.margin is not None:
            equity = self.margin.equity(_d(candle.c), self.wallet)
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

    def _process_futures(
        self, candle: Candle, account: FuturesAccount, run: FuturesRun
    ) -> PortfolioView:
        """Order of a candle: fills on the trade candle, then the funding times inside it, then
        the liquidation check on the mark candle's high and low."""
        symbol = self._settings.symbol
        mark = run.marks.get(candle.t)
        fills = self.matcher.on_candle(candle, mark)
        for info in self.matcher.drain_errors():
            self._reject(info)
        self.algos.tick(candle, self)
        funding = self._apply_funding(candle, account, run)
        if mark is None:
            self.mark_missing += 1
        high, low, close = (
            (candle.h, candle.l, candle.c) if mark is None else (mark.h, mark.l, mark.c)
        )
        events = account.check_liquidation(symbol, _d(high), _d(low), candle.t)
        mark_close = _d(close)
        equity = account.equity({symbol: mark_close})
        self._track_leverage(account, mark_close, equity)
        self.equity_curve.append(EquityPoint(candle.t, equity))
        net = account.net_size(symbol)
        view = PortfolioView(
            time=candle.t,
            quote_free=account.wallet.balance(account.quote_asset).free,
            base_total=net,
            base_free=net,
            equity=equity,
            open_orders=account.open_orders(symbol),
            new_fills=fills,
            rejected=self._pending,
            futures=FuturesView(account.views(symbol, mark_close), funding, events),
        )
        self._pending = []
        return view

    def _apply_funding(self, candle: Candle, account: FuturesAccount, run: FuturesRun) -> Decimal:
        """Funding times in [candle.t, candle.t + step) are charged at the mark price of their
        mark candle (its open). A time with no mark candle uses the trade close."""
        symbol = self._settings.symbol
        total = _ZERO
        end = candle.t + run.step_ms
        points = run.funding
        while self._funding_index < len(points) and points[self._funding_index].time < end:
            point = points[self._funding_index]
            self._funding_index += 1
            if point.time < candle.t:
                continue
            aligned = point.time - point.time % run.step_ms
            mark = run.marks.get(aligned)
            price = _d(candle.c) if mark is None else _d(mark.o)
            for cash in account.apply_funding_by_leg(symbol, point.rate, price, point.time):
                total += cash
                if cash < _ZERO:
                    self.funding_paid -= cash
                else:
                    self.funding_received += cash
        return total

    def _track_leverage(self, account: FuturesAccount, mark: Decimal, equity: Decimal) -> None:
        if equity <= _ZERO:
            return
        gross = sum((abs(p.size) * mark for p in account.positions(self._settings.symbol)), _ZERO)
        used = gross / equity
        if used > self.max_leverage_used:
            self.max_leverage_used = used

    def _margin_candle(self, candle: Candle) -> None:
        """F28: a liquidation at the low cancels the open orders, then sells the holdings."""
        if self.margin is None:
            return
        liquidation = self.margin.step(candle, self.wallet)
        if liquidation is not None:
            self.cancel_open(candle)
            self.margin.settle(self.wallet, liquidation)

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

    def cancel_open(self, candle: Candle) -> None:
        """F26: cancel every open order of the symbol (a liquidation cancels them on the venue)."""
        for order in self.account.open_orders(self._settings.symbol):
            self.cancel(order.order_id, candle)

    def place(self, req: OrderRequest, candle: Candle) -> Order:
        """The algo driver's venue: its children are placed like a strategy's orders."""
        return self._place(req, candle)

    def children(self, order_ids: Sequence[int]) -> list[Order]:
        return [self.account.order(order_id) for order_id in order_ids]

    def cancel_child(self, order_id: int, candle: Candle) -> None:
        self.cancel(order_id, candle)

    def _apply_intent(self, intent: Mapping[str, object], candle: Candle) -> list[Order]:
        if self.margin is not None and any(k in intent for k in _MARGIN_NO_LIST):
            raise shape_error("margin", "a margin backtest takes single orders: no oco, oto, algo")
        if "cancel" in intent:
            self.cancel(_order_id(intent["cancel"]), candle)
            return []
        if "algo_cancel" in intent:
            self.algos.cancel(_order_id(intent["algo_cancel"]), self, candle)
            return []
        if "algo" in intent:
            body = _mapping(intent["algo"], "algo")
            request = request_from_mapping(
                body, self._settings.symbol, self.futures_account is not None
            )
            self.algos.place(request, self, candle)
            return []
        if "oco" in intent:
            return list(self._place_oco(intent["oco"], candle))
        for kind in ("oto", "otoco"):
            if kind in intent:
                return list(self._place_list(kind, intent[kind], candle))
        return [self._place(to_request(intent, self._settings.symbol), candle)]

    def _place_list(self, kind: str, body: object, candle: Candle) -> tuple[Order, ...]:
        working, pending = list_legs(kind, body, self._settings.symbol)
        if working.symbol != self._settings.symbol or any(
            p.symbol != self._settings.symbol for p in pending
        ):
            raise unknown_symbol_error(working.symbol)
        ref = _d(candle.c)
        if working.type is OrderType.LIMIT_MAKER:
            validate_order(working, self._info, ref)
            self._check_would_take(working, ref)
        return self.account.place_list(working, pending, ref, candle.t)

    def _place(self, req: OrderRequest, candle: Candle) -> Order:
        if req.symbol != self._settings.symbol:
            raise unknown_symbol_error(req.symbol)
        if self.futures_account is None and (req.reduce_only or req.position_side != _BOTH):
            raise shape_error(
                "reduce_only", "reduce_only and position_side need a futures backtest"
            )
        ref = _d(candle.c)
        if req.type is OrderType.LIMIT_MAKER:
            validate_order(req, self._info, ref)
            self._check_would_take(req, ref)
        if (
            self.futures_account is not None
            and req.trailing_delta is not None
            and req.stop_price is not None
        ):
            check_activation(req.side, req.stop_price, ref)
        if self.margin is not None:
            self.margin.fund(req, ref, candle.t, self.wallet, self._info)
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
