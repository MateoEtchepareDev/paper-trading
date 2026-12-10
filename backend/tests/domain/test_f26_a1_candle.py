"""F26 A1 in a backtest (candle matcher). All numbers by hand; fees 0.1%, slippage 2 bps.

A BUY pays its fee in BTC (0.1% of the BTC it gets). A SELL pays in USDT (0.1% of the proceeds).
Candles: the working BUY 1 @100 fills on the candle after it is placed, at 100 (taker, 0.001 BTC
fee, 0.999 BTC arrive). The pending legs are placed on that fill and are matched from the next
candle on, as the candle snapshot is taken before the fill.
"""

from decimal import Decimal

from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.candle_matcher import CandleMatcher
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import (
    Candle,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

from .fixtures import BTCUSDT

D = Decimal
REF = D("100")
SYMBOLS = {"BTCUSDT": BTCUSDT}


def make(balances: dict[str, str] | None = None) -> tuple[Account, CandleMatcher]:
    wallet = Wallet({k: D(v) for k, v in (balances or {"USDT": "1000", "BTC": "0"}).items()})
    account = Account(wallet, SYMBOLS, FeeSchedule())
    settings = BacktestSettings(symbol="BTCUSDT", initial_balances={}, slippage_bps=D("2"))
    return account, CandleMatcher(account, settings, SYMBOLS)


def candle(t: int, o: float, h: float, low: float, c: float) -> Candle:
    return Candle(t=t, o=o, h=h, l=low, c=c, v=1000.0)


def req(
    side: Side,
    order_type: OrderType,
    qty: str | None = None,
    price: str | None = None,
    stop: str | None = None,
    quote: str | None = None,
) -> OrderRequest:
    return OrderRequest(
        symbol="BTCUSDT",
        side=side,
        type=order_type,
        quantity=None if qty is None else D(qty),
        quote_order_qty=None if quote is None else D(quote),
        price=None if price is None else D(price),
        stop_price=None if stop is None else D(stop),
        time_in_force=TimeInForce.GTC if order_type is OrderType.LIMIT else None,
    )


def test_oto_in_a_backtest_fills_the_working_buy_then_the_pending_sell() -> None:
    # c1 fills the BUY at 100: 1 BTC less 0.001 fee = 0.999 BTC. c2 (high 111 > 110) fills the
    # SELL 0.999 at 110 as maker: 109.89 USDT, fee 0.10989, so 109.78011.
    # USDT: 1000 - 100 + 109.78011 = 1009.78011.
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    working, sell = account.place_list(
        req(Side.BUY, OrderType.LIMIT, "1", "100"),
        [req(Side.SELL, OrderType.LIMIT_MAKER, "0.999", "110")],
        REF,
        0,
    )
    (buy_fill,) = matcher.on_candle(candle(1, 100, 101, 99, 100))
    assert (buy_fill.price, buy_fill.qty, buy_fill.commission) == (D("100"), D("1"), D("0.001"))
    assert working.status is OrderStatus.FILLED
    assert sell.status is OrderStatus.NEW

    (sell_fill,) = matcher.on_candle(candle(2, 100, 111, 99, 110))
    assert (sell_fill.price, sell_fill.qty, sell_fill.commission) == (
        D("110"),
        D("0.999"),
        D("0.10989"),
    )
    assert sell.status is OrderStatus.FILLED
    assert account.open_orders() == []
    assert account.locked_by_asset() == {}
    assert len(account.fills()) == 2
    assert account.order(sell.order_id).status is OrderStatus.FILLED


def test_a_pending_leg_is_not_matched_on_the_candle_that_placed_it() -> None:
    # The working buy fills on c1 and the pending sell is placed then, but c1 itself is not
    # matched for it: at c1 the sell's high (111) would have filled it, and it does not.
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    _, sell = account.place_list(
        req(Side.BUY, OrderType.LIMIT, "1", "100"),
        [req(Side.SELL, OrderType.LIMIT_MAKER, "0.999", "110")],
        REF,
        0,
    )
    matcher.on_candle(candle(1, 100, 111, 99, 100))
    assert sell.status is OrderStatus.NEW


def test_otoco_pair_in_a_backtest_is_an_oco_and_the_stop_wins_an_ambiguous_candle() -> None:
    # c2 has high 111 (the limit at 110 fires) and low 89 (the stop at 90 fires): the magnifier is
    # off, so the stop wins as in an OCO. It sells at 90 less 2 bps = 89.982 and the limit expires.
    # The fee is 0.1% of 89.892018 = 0.089892018, rounded down to 0.08989201.
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    working, upper, lower = account.place_list(
        req(Side.BUY, OrderType.LIMIT, "1", "100"),
        [
            req(Side.SELL, OrderType.LIMIT_MAKER, "0.999", "110"),
            req(Side.SELL, OrderType.STOP_LOSS, "0.999", stop="90"),
        ],
        REF,
        0,
    )
    matcher.on_candle(candle(1, 100, 101, 99, 100))
    assert working.status is OrderStatus.FILLED
    fills = matcher.on_candle(candle(2, 100, 111, 89, 100))
    assert [(f.order_id, f.price, f.qty, f.commission) for f in fills] == [
        (lower.order_id, D("89.982"), D("0.999"), D("0.08989201"))
    ]
    assert lower.status is OrderStatus.FILLED
    assert upper.status is OrderStatus.EXPIRED
    assert matcher.ambiguous_candles == 1


def test_cancelling_the_working_order_of_an_oto_before_its_fill_cancels_the_list() -> None:
    account, matcher = make({"USDT": "1000", "BTC": "0"})
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    working, sell = account.place_list(
        req(Side.BUY, OrderType.LIMIT, "1", "100"),
        [req(Side.SELL, OrderType.LIMIT_MAKER, "0.999", "110")],
        REF,
        0,
    )
    account.cancel(working.order_id, 0)
    assert sell.status is OrderStatus.CANCELED
    assert account.open_orders() == []
    assert account.locked_by_asset() == {}


def test_a_strategy_list_intent_needs_its_working_and_pending_legs() -> None:
    # The intent {"otoco": {"working": ..., "above": ...}} lacks "below": refused at 'otoco'.
    import pytest

    from papertrading.domain.engine.step import list_legs
    from papertrading.domain.errors import DomainError

    working = {
        "side": "BUY",
        "type": "LIMIT",
        "quantity": "1",
        "price": "100",
        "time_in_force": "GTC",
    }
    above = {"side": "SELL", "type": "LIMIT_MAKER", "quantity": "0.999", "price": "110"}
    with pytest.raises(DomainError) as exc:
        list_legs("otoco", {"working": working, "above": above}, "BTCUSDT")
    assert exc.value.info.location == "otoco"
    _, pending = list_legs("oto", {"working": working, "pending": above}, "BTCUSDT")
    assert [p.type for p in pending] == [OrderType.LIMIT_MAKER]
