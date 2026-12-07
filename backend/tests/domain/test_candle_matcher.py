from decimal import Decimal

from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.candle_matcher import CandleMatcher
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import (
    Candle,
    Fill,
    Order,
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


def candle(t: int, o: float, h: float, low: float, c: float, v: float = 1000.0) -> Candle:
    return Candle(t=t, o=o, h=h, l=low, c=c, v=v)


def make(
    balances: dict[str, str] | None = None,
    max_volume_pct: str | None = None,
    slippage: str = "2",
) -> tuple[Account, CandleMatcher]:
    wallet = Wallet({k: D(v) for k, v in (balances or {"USDT": "100000", "BTC": "10"}).items()})
    account = Account(wallet, SYMBOLS, FeeSchedule())
    settings = BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={},
        slippage_bps=D(slippage),
        max_volume_pct=None if max_volume_pct is None else D(max_volume_pct),
    )
    return account, CandleMatcher(account, settings, SYMBOLS)


def req(
    side: Side,
    order_type: OrderType,
    *,
    qty: str | None = None,
    quote: str | None = None,
    price: str | None = None,
    stop: str | None = None,
    tif: TimeInForce | None = None,
    trailing: int | None = None,
) -> OrderRequest:
    return OrderRequest(
        symbol="BTCUSDT",
        side=side,
        type=order_type,
        quantity=None if qty is None else D(qty),
        quote_order_qty=None if quote is None else D(quote),
        price=None if price is None else D(price),
        stop_price=None if stop is None else D(stop),
        time_in_force=tif,
        trailing_delta=trailing,
    )


def place(account: Account, request: OrderRequest, ref: Decimal = REF) -> Order:
    return account.place(request, ref, 0)


def only_fill(fills: list[Fill]) -> Fill:
    assert len(fills) == 1
    return fills[0]


def test_ac2_market_buy_fills_at_next_open_with_slippage():
    account, matcher = make()
    matcher.on_candle(candle(0, 200, 200, 200, 200))
    order = place(account, req(Side.BUY, OrderType.MARKET, qty="1"), D("200"))
    fill = only_fill(matcher.on_candle(candle(1, 200, 210, 190, 205)))
    assert fill.price == D("200.04")
    assert fill.qty == D("1")
    assert fill.is_maker is False
    assert fill.commission == D("0.001")
    assert fill.commission_asset == "BTC"
    assert order.status is OrderStatus.FILLED


def test_ac2_market_sell_fills_at_next_open_with_slippage_and_quote_fee():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    place(account, req(Side.SELL, OrderType.MARKET, qty="1"))
    fill = only_fill(matcher.on_candle(candle(1, 200, 210, 190, 205)))
    assert fill.price == D("199.96")
    assert fill.is_maker is False
    assert fill.commission == D("0.19996")
    assert fill.commission_asset == "USDT"


def test_ac2_quote_order_market_buy_sized_by_remaining_quote_at_fill_price():
    wallet = Wallet({"USDT": D("100000")})
    account = Account(wallet, SYMBOLS, FeeSchedule())
    matcher = CandleMatcher(account, BacktestSettings("BTCUSDT", {}), SYMBOLS)
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(account, req(Side.BUY, OrderType.MARKET, quote="1000"))
    fill = only_fill(matcher.on_candle(candle(1, 200, 201, 199, 200)))
    # 1000 / 200.04 = 4.99900019... rounded down to the 0.00001 lot step
    assert fill.price == D("200.04")
    assert fill.qty == D("4.999")
    assert fill.commission == D("0.004999")
    assert order.status is OrderStatus.FILLED
    assert wallet.balance("USDT").free == D("99000.00004")
    assert wallet.balance("USDT").locked == D("0")
    assert wallet.balance("BTC").free == D("4.994001")


def test_ac2_marketable_buy_limit_fills_at_open_with_slippage_as_taker():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    place(account, req(Side.BUY, OrderType.LIMIT, qty="1", price="201", tif=TimeInForce.GTC))
    fill = only_fill(matcher.on_candle(candle(1, 200, 205, 199, 202)))
    assert fill.price == D("200.04")
    assert fill.is_maker is False
    assert fill.commission == D("0.001")


def test_ac2_marketable_buy_limit_price_capped_at_limit():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    place(account, req(Side.BUY, OrderType.LIMIT, qty="1", price="200.01", tif=TimeInForce.GTC))
    fill = only_fill(matcher.on_candle(candle(1, 200, 205, 199, 202)))
    assert fill.price == D("200.01")


def test_ac2_resting_buy_limit_fills_only_strictly_through_as_maker():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(account, req(Side.BUY, OrderType.LIMIT, qty="1", price="95", tif=TimeInForce.GTC))
    assert matcher.on_candle(candle(1, 100, 101, 95, 99)) == []
    assert order.status is OrderStatus.NEW
    fill = only_fill(matcher.on_candle(candle(2, 100, 101, 94.99, 99)))
    assert fill.price == D("95")
    assert fill.is_maker is True
    assert fill.commission == D("0.001")


def test_ac2_resting_sell_limit_fills_only_strictly_through_as_maker():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(
        account, req(Side.SELL, OrderType.LIMIT, qty="1", price="105", tif=TimeInForce.GTC)
    )
    assert matcher.on_candle(candle(1, 100, 105, 99, 101)) == []
    assert order.status is OrderStatus.NEW
    fill = only_fill(matcher.on_candle(candle(2, 101, 105.5, 100, 104)))
    assert fill.price == D("105")
    assert fill.is_maker is True
    assert fill.commission == D("0.105")


def test_ac2_limit_maker_rests_and_fills_as_maker_at_limit():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    place(account, req(Side.BUY, OrderType.LIMIT_MAKER, qty="1", price="95"))
    fill = only_fill(matcher.on_candle(candle(1, 100, 101, 94.5, 99)))
    assert fill.price == D("95")
    assert fill.is_maker is True


def test_ac2_sell_stop_loss_gap_through_stop_fills_at_open():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    place(account, req(Side.SELL, OrderType.STOP_LOSS, qty="1", stop="90"))
    fill = only_fill(matcher.on_candle(candle(1, 85, 88, 84, 86)))
    assert fill.price == D("84.983")
    assert fill.is_maker is False
    assert fill.commission == D("0.084983")


def test_ac2_sell_stop_loss_low_equal_to_stop_triggers_at_stop_price():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    place(account, req(Side.SELL, OrderType.STOP_LOSS, qty="1", stop="90"))
    fill = only_fill(matcher.on_candle(candle(1, 95, 96, 90, 92)))
    assert fill.price == D("89.982")
    assert fill.is_maker is False


def test_ac2_buy_take_profit_triggers_when_price_falls_to_stop():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    place(account, req(Side.BUY, OrderType.TAKE_PROFIT, qty="1", stop="90"))
    fill = only_fill(matcher.on_candle(candle(1, 95, 96, 89, 92)))
    assert fill.price == D("90.018")
    assert fill.is_maker is False
    assert fill.commission == D("0.001")


def test_ac2_buy_stop_loss_gap_up_through_stop_fills_at_open():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    place(account, req(Side.BUY, OrderType.STOP_LOSS, qty="1", stop="103"))
    fill = only_fill(matcher.on_candle(candle(1, 104, 106, 103, 105)))
    assert fill.price == D("104.0208")
    assert fill.is_maker is False


def test_ac2_sell_stop_loss_limit_triggers_then_fills_on_later_strict_through():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(
        account,
        req(
            Side.SELL,
            OrderType.STOP_LOSS_LIMIT,
            qty="1",
            price="91",
            stop="90",
            tif=TimeInForce.GTC,
        ),
    )
    assert matcher.on_candle(candle(1, 90.5, 90.8, 89.9, 90.2)) == []
    assert order.status is OrderStatus.NEW
    fill = only_fill(matcher.on_candle(candle(2, 90.2, 91.5, 90, 91)))
    assert fill.price == D("91")
    assert fill.is_maker is True
    assert fill.commission == D("0.091")
    assert order.status is OrderStatus.FILLED


def test_ac1_order_placed_after_candle_is_not_matched_on_that_candle():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 101, 90, 100))
    place(account, req(Side.BUY, OrderType.LIMIT, qty="1", price="90", tif=TimeInForce.GTC))
    assert matcher.on_candle(candle(1, 100, 101, 90, 95)) == []


def test_ac3_sell_trailing_from_placement_triggers_on_worse_order_first():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(account, req(Side.SELL, OrderType.STOP_LOSS, qty="1", trailing=500))
    # level 100 * 0.95 = 95 from the placement close; low 94 hits it before the high 110
    fill = only_fill(matcher.on_candle(candle(1, 100, 110, 94, 100)))
    assert fill.price == D("94.981")
    assert fill.is_maker is False
    assert order.status is OrderStatus.FILLED


def test_ac3_sell_trailing_follows_highest_price_then_triggers():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(account, req(Side.SELL, OrderType.STOP_LOSS, qty="1", trailing=500))
    assert matcher.on_candle(candle(1, 100, 104, 99, 103)) == []  # level 95, high 104
    assert matcher.on_candle(candle(2, 103, 106, 101, 105)) == []  # level 98.8, high 106
    fill = only_fill(matcher.on_candle(candle(3, 104, 105, 98, 99)))  # level 100.7
    assert fill.price == D("100.67986")
    assert order.status is OrderStatus.FILLED


def test_ac3_sell_trailing_with_activation_price_starts_tracking_when_reached():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(account, req(Side.SELL, OrderType.STOP_LOSS, qty="1", trailing=500))
    # OrderRequest forbids stop_price with trailing_delta, so the activation price is set here
    order.stop_price = D("95")
    assert matcher.on_candle(candle(1, 99, 100, 97, 98)) == []  # low 97 does not reach 95
    assert matcher.on_candle(candle(2, 98, 99, 94, 96)) == []  # activates, extreme = high 99
    assert matcher.on_candle(candle(3, 96, 101, 97, 100)) == []  # level 94.05, extreme 101
    fill = only_fill(matcher.on_candle(candle(4, 100, 100.5, 93, 94)))  # level 95.95
    assert fill.price == D("95.93081")


def test_ac3_buy_trailing_with_activation_price_tracks_lowest_then_triggers():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(account, req(Side.BUY, OrderType.TAKE_PROFIT, qty="1", trailing=200))
    order.stop_price = D("102")
    assert matcher.on_candle(candle(1, 100.5, 101, 100, 100.8)) == []  # high 101 < 102
    assert matcher.on_candle(candle(2, 100.8, 102.5, 100.2, 102.2)) == []  # activates, low 100.2
    assert matcher.on_candle(candle(3, 101, 101.5, 100.5, 101.2)) == []  # level 102.204
    fill = only_fill(matcher.on_candle(candle(4, 101.8, 103, 101.5, 102.5)))
    assert fill.price == D("102.2244408")
    assert fill.is_maker is False


def test_ac4_oco_both_legs_in_one_candle_stop_wins_and_counts_one_ambiguous_candle():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    limit_leg, stop_leg = account.place_oco(
        req(Side.SELL, OrderType.LIMIT_MAKER, qty="1", price="110"),
        req(Side.SELL, OrderType.STOP_LOSS, qty="1", stop="95"),
        REF,
        0,
    )
    fill = only_fill(matcher.on_candle(candle(1, 100, 111, 94, 100)))
    assert fill.order_id == stop_leg.order_id
    assert fill.price == D("94.981")
    assert stop_leg.status is OrderStatus.FILLED
    assert limit_leg.status is OrderStatus.EXPIRED
    assert matcher.ambiguous_candles == 1


def test_ac4_oco_only_limit_leg_fills_and_no_ambiguity():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    limit_leg, stop_leg = account.place_oco(
        req(Side.SELL, OrderType.LIMIT_MAKER, qty="1", price="110"),
        req(Side.SELL, OrderType.STOP_LOSS, qty="1", stop="95"),
        REF,
        0,
    )
    fill = only_fill(matcher.on_candle(candle(1, 100, 111, 99, 105)))
    assert fill.order_id == limit_leg.order_id
    assert fill.price == D("110")
    assert fill.is_maker is True
    assert stop_leg.status is OrderStatus.EXPIRED
    assert matcher.ambiguous_candles == 0


def test_ac5_ioc_marketable_limit_fills_at_open():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(
        account, req(Side.BUY, OrderType.LIMIT, qty="1", price="200", tif=TimeInForce.IOC)
    )
    fill = only_fill(matcher.on_candle(candle(1, 195, 196, 194, 195.5)))
    assert fill.price == D("195.039")
    assert order.status is OrderStatus.FILLED


def test_ac5_ioc_not_marketable_at_open_expires_even_if_strictly_through_later():
    account, matcher = make()
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(
        account, req(Side.BUY, OrderType.LIMIT, qty="1", price="190", tif=TimeInForce.IOC)
    )
    assert matcher.on_candle(candle(1, 195, 196, 189, 192)) == []
    assert order.status is OrderStatus.EXPIRED


def test_ac5_fok_with_volume_cap_too_small_expires_without_fill():
    account, matcher = make(max_volume_pct="10")
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(
        account, req(Side.BUY, OrderType.LIMIT, qty="1", price="200", tif=TimeInForce.FOK)
    )
    assert matcher.on_candle(candle(1, 195, 196, 194, 195.5, v=1.0)) == []  # cap 0.1 < 1
    assert order.status is OrderStatus.EXPIRED
    assert order.executed_qty == D("0")


def test_ac5_fok_within_volume_cap_fills_fully():
    account, matcher = make(max_volume_pct="10")
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(
        account, req(Side.BUY, OrderType.LIMIT, qty="0.05", price="200", tif=TimeInForce.FOK)
    )
    fill = only_fill(matcher.on_candle(candle(1, 195, 196, 194, 195.5, v=1.0)))
    assert fill.qty == D("0.05")
    assert fill.price == D("195.039")
    assert order.status is OrderStatus.FILLED


def test_ac5_ioc_with_volume_cap_fills_part_and_expires_rest():
    account, matcher = make(max_volume_pct="10")
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(
        account, req(Side.BUY, OrderType.LIMIT, qty="1", price="200", tif=TimeInForce.IOC)
    )
    fill = only_fill(matcher.on_candle(candle(1, 195, 196, 194, 195.5, v=1.0)))
    assert fill.qty == D("0.1")
    assert order.status is OrderStatus.EXPIRED
    assert order.executed_qty == D("0.1")


def test_ac5_gtc_with_volume_cap_fills_a_slice_per_candle_and_rests():
    account, matcher = make(max_volume_pct="10")
    matcher.on_candle(candle(0, 100, 100, 100, 100))
    order = place(
        account, req(Side.BUY, OrderType.LIMIT, qty="1", price="100", tif=TimeInForce.GTC)
    )
    fill = only_fill(matcher.on_candle(candle(1, 101, 101, 99, 100, v=1.0)))
    assert fill.qty == D("0.1")
    assert fill.is_maker is True
    assert order.status is OrderStatus.PARTIALLY_FILLED
    fill = only_fill(matcher.on_candle(candle(2, 101, 101, 99, 100, v=1.0)))
    assert fill.qty == D("0.1")
    assert order.executed_qty == D("0.2")
    assert order.status is OrderStatus.PARTIALLY_FILLED


def test_rule1_stop_limit_marketable_at_trigger_fills_taker_on_trigger_candle():
    account, matcher = make()
    matcher.on_candle(candle(0, 60000, 60100, 59900, 60000))
    order = place(
        account,
        req(
            Side.SELL,
            OrderType.STOP_LOSS_LIMIT,
            qty="0.01",
            price="58900",
            stop="59000",
            tif=TimeInForce.GTC,
        ),
        D("60000"),
    )
    # trigger at the stop 59000 is marketable against limit 58900: taker, 59000 * (1 - 2 bps)
    fill = only_fill(matcher.on_candle(candle(1, 60000, 60100, 58950, 59000)))
    assert fill.price == D("58988.2")
    assert fill.is_maker is False
    assert order.status is OrderStatus.FILLED


def test_rule1_stop_limit_gap_past_limit_rests_and_fills_maker_from_next_candle():
    account, matcher = make()
    matcher.on_candle(candle(0, 60000, 60100, 59900, 60000))
    order = place(
        account,
        req(
            Side.SELL,
            OrderType.STOP_LOSS_LIMIT,
            qty="0.01",
            price="58900",
            stop="59000",
            tif=TimeInForce.GTC,
        ),
        D("60000"),
    )
    # open 58800 gapped below the stop, so the trigger is the open; not marketable at 58900
    assert matcher.on_candle(candle(1, 58800, 58850, 58700, 58750)) == []
    assert order.status is OrderStatus.NEW
    # the resting limit only fills from the next candle, strictly through
    fill = only_fill(matcher.on_candle(candle(2, 58850, 58901, 58850, 58880)))
    assert fill.price == D("58900")
    assert fill.is_maker is True
    assert fill.commission == D("0.589")
