"""F06 tester: hand-worked scenarios through run_backtest and Engine (BTCUSDT)."""

import random
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal

from papertrading.domain.engine import BacktestSettings, Engine, PortfolioView, run_backtest
from papertrading.domain.engine.backtest import BacktestResult
from papertrading.domain.errors import ErrorCode
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.candle_matcher import CandleMatcher
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import (
    Candle,
    Order,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

from .fixtures import BTCUSDT

D = Decimal
SYMBOLS = {"BTCUSDT": BTCUSDT}
Intents = Sequence[Mapping[str, object]]
Strategy = Callable[[Candle, PortfolioView], Intents]


def cd(t: int, o: float, h: float, low: float, c: float, v: float = 1000.0) -> Candle:
    return Candle(t=t, o=o, h=h, l=low, c=c, v=v)


def script(actions: Mapping[int, Intents], seen: list[PortfolioView] | None = None) -> Strategy:
    def strat(candle: Candle, view: PortfolioView) -> Intents:
        if seen is not None:
            seen.append(view)
        return actions.get(candle.t, [])

    return strat


def run(
    candles: Sequence[Candle],
    strategy: Strategy,
    *,
    usdt: str = "100000",
    btc: str = "0",
    slippage: str = "2",
    max_volume_pct: str | None = None,
) -> BacktestResult:
    settings = BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={"USDT": D(usdt), "BTC": D(btc)},
        fees=FeeSchedule(),
        slippage_bps=D(slippage),
        max_volume_pct=None if max_volume_pct is None else D(max_volume_pct),
    )
    return run_backtest(candles, settings, SYMBOLS, strategy)


def bal(result: BacktestResult, asset: str) -> tuple[Decimal, Decimal]:
    for b in result.final_balances:
        if b.asset == asset:
            return b.free, b.locked
    return D("0"), D("0")


def order_of(result: BacktestResult, order_id: int) -> Order:
    return next(o for o in result.orders if o.order_id == order_id)


def buy(qty: str, price: str | None, tif: str | None = "GTC", **extra: object) -> dict[str, object]:
    intent: dict[str, object] = {"side": "BUY", "type": "LIMIT" if price else "MARKET"}
    intent["quantity"] = qty
    if price is not None:
        intent["price"] = price
    if tif is not None:
        intent["time_in_force"] = tif
    intent.update(extra)
    return intent


def sell_market_like(
    order_type: str, qty: str, stop: str | None, **extra: object
) -> dict[str, object]:
    intent: dict[str, object] = {"side": "SELL", "type": order_type, "quantity": qty}
    if stop is not None:
        intent["stop_price"] = stop
    intent.update(extra)
    return intent


# ---------------------------------------------------------------- AC1 / AC2 limit rules


def test_s1_no_look_ahead_limit_at_candle_low() -> None:
    # Candle 0 low = 59000; BUY LIMIT 59000 placed after candle 0 closes.
    candles = [
        cd(0, 59800, 59900, 59000, 59500),
        cd(1, 59600, 59700, 59000, 59650),  # low == limit: NOT strictly through
        cd(2, 59500, 59600, 58950, 59100),  # low 58950 < 59000: fills at limit
    ]
    r = run(candles, script({0: [buy("0.01", "59000")]}))
    assert len(r.fills) == 1
    f = r.fills[0]
    assert f.time == 2
    assert f.price == D("59000")
    assert f.is_maker is True
    assert f.qty == D("0.01")
    assert f.commission == D("0.00001")  # 0.1% of 0.01 BTC, BUY fee in base
    assert f.commission_asset == "BTC"
    assert bal(r, "BTC") == (D("0.00999"), D("0"))
    # 590 locked at 59000, filled -> USDT free = 100000 - 590
    assert bal(r, "USDT") == (D("99410"), D("0"))


def test_s1b_no_fill_on_placement_candle_even_if_low_is_through() -> None:
    # Order placed after candle 0 closes; candle 0's own low is never re-checked.
    candles = [cd(0, 60000, 60100, 59000, 59500), cd(1, 59600, 59700, 59200, 59300)]
    r = run(candles, script({0: [buy("0.01", "59100")]}))
    assert r.fills == []  # candle 1 low 59200 > 59100 -> still resting


def test_limit_marketable_at_open_fills_at_open_with_slippage_capped_by_limit() -> None:
    # open 60000 -> slippage price 60012; limit 60005 is the cap, so fill = 60005.
    candles = [cd(0, 60000, 60000, 60000, 60000), cd(1, 60000, 60100, 59900, 60050)]
    r = run(candles, script({0: [buy("0.01", "60005")]}))
    assert [f.price for f in r.fills] == [D("60005")]
    assert r.fills[0].is_maker is False


def test_limit_marketable_at_open_slippage_when_limit_is_loose() -> None:
    candles = [cd(0, 60000, 60000, 60000, 60000), cd(1, 60000, 60100, 59900, 60050)]
    r = run(candles, script({0: [buy("0.01", "61000")]}))
    assert [f.price for f in r.fills] == [D("60012")]  # 60000 * 1.0002
    assert r.fills[0].is_maker is False


def test_sell_limit_marketable_at_open_fills_at_open_with_slippage() -> None:
    candles = [cd(0, 60000, 60000, 60000, 60000), cd(1, 60000, 60100, 59900, 60050)]
    intent = {
        "side": "SELL",
        "type": "LIMIT",
        "quantity": "0.01",
        "price": "59000",
        "time_in_force": "GTC",
    }
    r = run(candles, script({0: [intent]}), btc="1")
    assert [f.price for f in r.fills] == [D("59988")]  # max(60000*0.9998, 59000)
    assert r.fills[0].is_maker is False


def test_limit_maker_marketable_at_placement_would_take() -> None:
    candles = [cd(0, 60000, 60000, 60000, 60000), cd(1, 60000, 60100, 59900, 60050)]
    intent = {"side": "BUY", "type": "LIMIT_MAKER", "quantity": "0.01", "price": "60500"}
    seen: list[PortfolioView] = []
    r = run(candles, script({0: [intent]}, seen))
    assert r.fills == []
    assert [e.code for e in seen[1].rejected] == [ErrorCode.WOULD_TAKE]


def test_limit_maker_resting_fills_at_limit_maker() -> None:
    candles = [cd(0, 60000, 60000, 60000, 60000), cd(1, 60000, 60100, 59000, 59500)]
    intent = {"side": "BUY", "type": "LIMIT_MAKER", "quantity": "0.01", "price": "59500"}
    r = run(candles, script({0: [intent]}))
    assert [f.price for f in r.fills] == [D("59500")]
    assert r.fills[0].is_maker is True


def test_market_buy_fills_next_open_with_slippage_taker() -> None:  # S2
    candles = [
        cd(0, 59800, 60100, 59700, 60000),
        cd(1, 60000, 60500, 59800, 60200),
        cd(2, 60200, 60300, 60100, 60250),
    ]
    r = run(candles, script({0: [{"side": "BUY", "type": "MARKET", "quantity": "0.01"}]}))
    assert len(r.fills) == 1
    f = r.fills[0]
    assert f.time == 1
    assert f.price == D("60012")  # 60000 * 1.0002
    assert f.quote_qty == D("600.12")
    assert f.is_maker is False
    assert f.commission == D("0.00001")
    assert bal(r, "BTC") == (D("0.00999"), D("0"))
    assert bal(r, "USDT") == (D("99399.88"), D("0"))


def test_stop_loss_fill_at_stop_with_slippage_s3a() -> None:  # S3a
    candles = [
        cd(0, 60000, 60100, 59900, 60000),
        cd(1, 60000, 60100, 58950, 59000),  # low 58950 through stop 59000, open above
    ]
    r = run(candles, script({0: [sell_market_like("STOP_LOSS", "0.01", "59000")]}), btc="1")
    assert [f.price for f in r.fills] == [D("58988.2")]  # 59000 * 0.9998
    f = r.fills[0]
    assert f.is_maker is False
    assert f.quote_qty == D("589.882")
    assert f.commission == D("0.589882")
    assert bal(r, "USDT") == (D("100589.292118"), D("0"))
    assert bal(r, "BTC") == (D("0.99"), D("0"))


def test_stop_loss_gap_fills_at_open_with_slippage_s3b() -> None:  # S3b
    candles = [
        cd(0, 60000, 60100, 59900, 60000),
        cd(1, 58000, 58100, 57900, 58050),  # opens below stop 59000
    ]
    r = run(candles, script({0: [sell_market_like("STOP_LOSS", "0.01", "59000")]}), btc="1")
    assert [f.price for f in r.fills] == [D("57988.4")]  # 58000 * 0.9998


def test_stop_loss_not_triggered_when_low_above_stop() -> None:
    candles = [cd(0, 60000, 60100, 59900, 60000), cd(1, 60000, 60100, 59000, 59500)]
    r = run(candles, script({0: [sell_market_like("STOP_LOSS", "0.01", "58000")]}), btc="1")
    assert r.fills == []


def test_take_profit_sell_triggers_on_high_and_gap() -> None:
    candles = [
        cd(0, 60000, 60100, 59900, 60000),
        cd(1, 61000, 62500, 60900, 62000),  # high through 62000
    ]
    r = run(candles, script({0: [sell_market_like("TAKE_PROFIT", "0.01", "62000")]}), btc="1")
    assert [f.price for f in r.fills] == [D("61987.6")]  # 62000 * 0.9998
    gap = [cd(0, 60000, 60100, 59900, 60000), cd(1, 63000, 63500, 62900, 63200)]
    r2 = run(gap, script({0: [sell_market_like("TAKE_PROFIT", "0.01", "62000")]}), btc="1")
    assert [f.price for f in r2.fills] == [D("62987.4")]  # open 63000 * 0.9998


def test_buy_take_profit_falls_to_stop_and_buy_stop_loss_rises() -> None:
    falling = [cd(0, 60000, 60100, 59900, 60000), cd(1, 60000, 60100, 58950, 59200)]
    intent = {"side": "BUY", "type": "TAKE_PROFIT", "quantity": "0.01", "stop_price": "59000"}
    r = run(falling, script({0: [intent]}))
    assert [f.price for f in r.fills] == [D("59011.8")]  # 59000 * 1.0002
    rising = [cd(0, 60000, 60100, 59900, 60000), cd(1, 61000, 62500, 60900, 62100)]
    intent2 = {"side": "BUY", "type": "STOP_LOSS", "quantity": "0.01", "stop_price": "62000"}
    r2 = run(rising, script({0: [intent2]}))
    assert [f.price for f in r2.fills] == [D("62012.4")]  # 62000 * 1.0002


def test_stop_loss_limit_trigger_on_equal_low_no_fill_then_fill_s4() -> None:  # S4
    # Trigger candle: opens below the stop (gap to 58800), high equal to limit 58900 -> no fill.
    # SELL limit fills when high is strictly above the limit (spec table).
    candles = [
        cd(0, 60000, 60100, 59900, 60000),
        cd(1, 58800, 58900, 58800, 58850),
        cd(2, 58850, 58901, 58850, 58880),  # high 58901 strictly through 58900
    ]
    intent = {
        "side": "SELL",
        "type": "STOP_LOSS_LIMIT",
        "quantity": "0.01",
        "stop_price": "59000",
        "price": "58900",
        "time_in_force": "GTC",
    }
    r = run(candles, script({0: [intent]}), btc="1")
    assert [f.time for f in r.fills] == [2]
    assert r.fills[0].price == D("58900")
    assert r.fills[0].is_maker is True
    assert r.fills[0].commission == D("0.589")


def test_stop_loss_limit_literal_lead_scenario_probe() -> None:
    # Literal lead probe: trigger candle low == 58900 with open 60000 and high 60100.
    # The trigger candle's high (60100) is strictly above the SELL limit, so spec says fill.
    candles = [
        cd(0, 60000, 60100, 59900, 60000),
        cd(1, 60000, 60100, 58900, 59500),
    ]
    intent = {
        "side": "SELL",
        "type": "STOP_LOSS_LIMIT",
        "quantity": "0.01",
        "stop_price": "59000",
        "price": "58900",
        "time_in_force": "GTC",
    }
    r = run(candles, script({0: [intent]}), btc="1")
    # fix round 1: triggers at the stop 59000, which is marketable against limit 58900: taker
    assert [f.price for f in r.fills] == [D("58988.2")]
    assert r.fills[0].is_maker is False
    assert r.fills[0].time == 1


def test_gtc_limit_resting_partial_then_expire_check_gtc_cap() -> None:  # S8c
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60100, 58900, 59500, v=0.05),
        cd(2, 59500, 59600, 58900, 59100, v=0.05),
    ]
    r = run(candles, script({0: [buy("0.01", "59000")]}), max_volume_pct="1")
    assert [(f.time, f.qty, f.price, f.is_maker) for f in r.fills] == [
        (1, D("0.0005"), D("59000"), True),
        (2, D("0.0005"), D("59000"), True),
    ]
    assert order_of(r, 1).status is OrderStatus.PARTIALLY_FILLED
    assert order_of(r, 1).executed_qty == D("0.001")


# ---------------------------------------------------------------- AC3 trailing


def test_s5_trailing_sell_from_placement_worst_case_fill() -> None:  # S5
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60000, 59900, 60000),
        cd(2, 60500, 61000, 60400, 61000),
        cd(3, 61500, 62000, 61500, 62000),
        cd(4, 62000, 62000, 61380, 61500),  # 61380 == 62000 * 0.99 exactly
    ]
    intent = sell_market_like("STOP_LOSS", "0.01", None, trailing_delta=100)
    r = run(candles, script({0: [intent]}), btc="1")
    assert len(r.fills) == 1
    f = r.fills[0]
    assert f.time == 4
    assert f.price == D("61367.724")  # 61380 * 0.9998
    assert f.quote_qty == D("613.67724")
    assert f.commission == D("0.61367724")
    assert f.is_maker is False
    assert r.ambiguous_candles == 0


def test_trailing_sell_worse_order_checks_old_extreme_first() -> None:
    # Candle 3 makes a new high 62000 and its low 60300 is within 1% of the OLD extreme 61000.
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60000, 59900, 60000),
        cd(2, 60500, 61000, 60400, 60800),
        cd(3, 61000, 62000, 60300, 61500),
    ]
    intent = sell_market_like("STOP_LOSS", "0.01", None, trailing_delta=100)
    r = run(candles, script({0: [intent]}), btc="1")
    assert [f.price for f in r.fills] == [D("60377.922")]  # 60390 * 0.9998, not 61352
    assert r.fills[0].time == 3


def test_trailing_sell_new_extreme_without_trigger_is_not_triggered() -> None:
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 61000, 60000, 60800),  # new high 61000, low far above 1% level
        cd(2, 60800, 62000, 60700, 61900),  # new high 62000 (level 61380), low 60700 no trigger
    ]
    intent = sell_market_like("STOP_LOSS", "0.01", None, trailing_delta=100)
    r = run(candles, script({0: [intent]}), btc="1")
    assert r.fills == []


def test_trailing_buy_tracks_low_and_triggers_on_rise() -> None:
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60100, 59900, 60000),  # extreme -> 59900
        cd(2, 59950, 60400, 59500, 60000),  # level 60499 not hit; extreme -> 59500
        cd(3, 59600, 60600, 59600, 60000),  # level 59500*1.01 = 60095 hit by high 60600
    ]
    intent = {"side": "BUY", "type": "STOP_LOSS", "quantity": "0.01", "trailing_delta": 100}
    r = run(candles, script({0: [intent]}))
    assert [f.price for f in r.fills] == [D("60107.019")]  # 60095 * 1.0002
    assert r.fills[0].time == 3
    assert bal(r, "USDT") == (D("99398.92981"), D("0"))


def test_trailing_with_activation_price_s6() -> None:  # S6
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60500, 59300, 60000),  # 59300 is 1% below ref, but not active yet
        cd(2, 60200, 61200, 60100, 61000),  # high 61200 >= stop_price 61000 -> activates
        cd(3, 61000, 61500, 60500, 61200),  # old extreme 61200 -> level 60588, low 60500 hits
    ]
    intent = sell_market_like("STOP_LOSS", "0.01", "61000", trailing_delta=100)
    r = run(candles, script({0: [intent]}), btc="1")
    assert len(r.fills) == 1
    assert r.fills[0].time == 3
    assert r.fills[0].price == D("60575.8824")  # 60588 * 0.9998


def test_trailing_with_activation_inactive_no_trigger_below_activation() -> None:
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60500, 59000, 59500),
        cd(2, 59500, 60900, 59000, 60000),
    ]
    intent = sell_market_like("STOP_LOSS", "0.01", "61000", trailing_delta=100)
    r = run(candles, script({0: [intent]}), btc="1")
    assert r.fills == []
    assert order_of(r, 1).status is OrderStatus.NEW


# ---------------------------------------------------------------- AC4 OCO (matcher level)


def _oco_matcher() -> tuple[Account, CandleMatcher]:
    from papertrading.domain.engine.settings import BacktestSettings as S

    wallet = Wallet({"USDT": D("100000"), "BTC": D("1")})
    account = Account(wallet, SYMBOLS, FeeSchedule())
    matcher = CandleMatcher(account, S(symbol="BTCUSDT", initial_balances={}), SYMBOLS)
    return account, matcher


def _oco_legs(account: Account) -> None:
    above = OrderRequest(
        symbol="BTCUSDT",
        side=Side.SELL,
        type=OrderType.LIMIT_MAKER,
        quantity=D("0.01"),
        price=D("63000"),
    )
    below = OrderRequest(
        symbol="BTCUSDT",
        side=Side.SELL,
        type=OrderType.STOP_LOSS_LIMIT,
        quantity=D("0.01"),
        stop_price=D("58000"),
        price=D("57900"),
        time_in_force=TimeInForce.GTC,
    )
    account.place_oco(above, below, D("60000"), 0)


def test_s7_oco_both_legs_in_one_candle_stop_wins() -> None:  # S7 (matcher level)
    account, matcher = _oco_matcher()
    _oco_legs(account)
    fills = matcher.on_candle(cd(1, 60000, 63500, 57000, 60000))
    assert matcher.ambiguous_candles == 1
    assert account.order(1).status is OrderStatus.EXPIRED
    assert account.order(2).status is OrderStatus.FILLED
    # fix round 1: trigger 58000 is marketable against limit 57900: taker at 58000 * 0.9998
    assert [f.price for f in fills] == [D("57988.4")]
    assert fills[0].is_maker is False
    assert fills[0].order_id == 2


def test_oco_only_limit_leg_fires_no_ambiguity() -> None:
    account, matcher = _oco_matcher()
    _oco_legs(account)
    fills = matcher.on_candle(cd(1, 60000, 63500, 59000, 63200))
    assert matcher.ambiguous_candles == 0
    assert [f.price for f in fills] == [D("63000")]
    assert account.order(2).status is OrderStatus.EXPIRED


# ---------------------------------------------------------------- AC5 TIF and volume cap


def test_s8a_ioc_not_marketable_expires_without_resting() -> None:  # S8a
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60100, 58000, 59500),  # low 58000 would rest-fill a GTC
    ]
    r = run(candles, script({0: [buy("0.01", "59000", tif="IOC")]}))
    assert r.fills == []
    assert order_of(r, 1).status is OrderStatus.EXPIRED
    assert bal(r, "USDT") == (D("100000"), D("0"))


def test_s8b_fok_with_volume_cap_too_small_expires() -> None:  # S8b
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60500, 59500, 60200, v=0.05),  # cap = 0.05 * 1% = 0.0005 BTC
    ]
    r = run(candles, script({0: [buy("0.01", "61000", tif="FOK")]}), max_volume_pct="1")
    assert r.fills == []
    assert order_of(r, 1).status is OrderStatus.EXPIRED


def test_ioc_with_volume_cap_partial_then_expire_rest() -> None:
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60500, 59500, 60200, v=0.05),
        cd(2, 60000, 60500, 59500, 60200, v=0.05),
    ]
    r = run(candles, script({0: [buy("0.01", "61000", tif="IOC")]}), max_volume_pct="1")
    assert [(f.time, f.qty, f.price) for f in r.fills] == [(1, D("0.0005"), D("60012"))]
    assert order_of(r, 1).status is OrderStatus.EXPIRED
    assert order_of(r, 1).executed_qty == D("0.0005")


def test_market_with_volume_cap_never_rests() -> None:
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60500, 59500, 60200, v=0.05),
        cd(2, 60000, 60500, 59500, 60200, v=0.05),
    ]
    r = run(
        candles,
        script({0: [{"side": "BUY", "type": "MARKET", "quantity": "0.01"}]}),
        max_volume_pct="1",
    )
    assert [(f.time, f.qty) for f in r.fills] == [(1, D("0.0005"))]
    assert order_of(r, 1).status is OrderStatus.EXPIRED


def test_fok_with_volume_cap_enough_volume_fills_fully() -> None:
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60500, 59500, 60200, v=1.0),  # cap 0.01 BTC
    ]
    r = run(candles, script({0: [buy("0.01", "61000", tif="FOK")]}), max_volume_pct="1")
    assert [f.qty for f in r.fills] == [D("0.01")]
    assert order_of(r, 1).status is OrderStatus.FILLED


# ---------------------------------------------------------------- AC6 bad intents, S9, S10


def test_s9_quote_market_buy_1000_usdt() -> None:  # S9
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60100, 59900, 60050),
    ]
    intent = {"side": "BUY", "type": "MARKET", "quote_order_qty": "1000"}
    r = run(candles, script({0: [intent]}))
    assert len(r.fills) == 1
    f = r.fills[0]
    # 1000 / 60012 = 0.016663... -> floor to 0.00001 = 0.01666
    assert f.qty == D("0.01666")
    assert f.price == D("60012")
    assert f.quote_qty == D("999.79992")
    assert f.commission == D("0.00001666")
    assert order_of(r, 1).status is OrderStatus.FILLED
    assert bal(r, "USDT") == (D("99000.20008"), D("0"))
    assert bal(r, "BTC") == (D("0.01664334"), D("0"))


def test_s10_bad_intents_rejected_visible_and_run_continues() -> None:  # S10
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60100, 59900, 60050),
        cd(2, 60050, 60200, 59900, 60100),
    ]
    bad: list[Mapping[str, object]] = [
        {"side": "BUY"},
        {
            "side": "BUY",
            "type": "LIMIT",
            "quantity": "0.000015",
            "price": "59000",
            "time_in_force": "GTC",
        },
        {
            "side": "BUY",
            "type": "LIMIT",
            "quantity": "10",
            "price": "60000",
            "time_in_force": "GTC",
        },
        {"cancel": 999},
    ]
    seen: list[PortfolioView] = []
    actions: dict[int, Intents] = {
        0: bad,
        1: [{"side": "BUY", "type": "MARKET", "quantity": "0.01"}],
    }
    r = run(candles, script(actions, seen))
    codes = [e.code for e in seen[1].rejected]
    assert codes == [
        ErrorCode.ORDER_SHAPE,
        ErrorCode.FILTER_LOT_SIZE,
        ErrorCode.INSUFFICIENT_BALANCE,
        ErrorCode.ORDER_NOT_FOUND,
    ]
    assert [e.code for e in r.rejected] == codes
    assert len(seen[2].rejected) == 0
    assert [f.time for f in r.fills] == [2]  # run continued past the bad intents
    assert r.final_balances is not None


# ---------------------------------------------------------------- S11 equity, AC7 invariant


def test_s11_equity_after_three_candles_holding_0_01_btc() -> None:  # S11
    candles = [
        cd(0, 60000, 60000, 60000, 60000),
        cd(1, 60000, 60500, 59800, 60200),
        cd(2, 60200, 60800, 60100, 60500),
        cd(3, 60500, 61200, 60400, 61000),
    ]
    r = run(candles, script({0: [{"side": "BUY", "type": "MARKET", "quantity": "0.01"}]}))
    # USDT 100000 - 600.12 = 99399.88 ; BTC 0.00999 ; equity at close 61000
    assert r.equity_curve[3].equity == D("99399.88") + D("0.00999") * D("61000")
    assert r.equity_curve[3].equity == D("100009.27")
    assert r.equity_curve[1].equity == D("99399.88") + D("0.00999") * D("60200")


def test_ac7_buy_and_hold_over_1000_generated_candles() -> None:
    rng = random.Random(42)
    price = 60000.0
    candles: list[Candle] = []
    for t in range(1000):
        o = price
        c = round(o * (1 + rng.uniform(-0.003, 0.003)), 2)
        h = round(max(o, c) * (1 + rng.uniform(0, 0.002)), 2)
        low = round(min(o, c) * (1 - rng.uniform(0, 0.002)), 2)
        candles.append(cd(t, o, h, low, c))
        price = c
    r = run(candles, script({0: [{"side": "BUY", "type": "MARKET", "quantity": "0.5"}]}))
    fill_price = D(str(candles[1].o)) * D("1.0002")
    usdt = D("100000") - D("0.5") * fill_price
    btc = D("0.5") - D("0.0005")
    last_close = D(str(candles[-1].c))
    assert len(r.equity_curve) == 1000
    assert r.equity_curve[-1].equity == usdt + btc * last_close
    assert bal(r, "USDT")[0] == usdt
    assert bal(r, "BTC")[0] == btc


def test_ac7_random_strategy_keeps_locked_funds_invariant_every_candle() -> None:
    rng = random.Random(7)
    price = 60000.0
    candles: list[Candle] = []
    for t in range(1000):
        o = price
        c = round(o * (1 + rng.uniform(-0.004, 0.004)), 2)
        h = round(max(o, c) * (1 + rng.uniform(0, 0.003)), 2)
        low = round(min(o, c) * (1 - rng.uniform(0, 0.003)), 2)
        candles.append(cd(t, o, h, low, c, v=rng.uniform(0.5, 20)))
        price = c

    settings = BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={"USDT": D("100000"), "BTC": D("1")},
        max_volume_pct=D("5"),
    )
    engine = Engine(settings, SYMBOLS)
    for candle in candles:
        view = engine.process(candle)
        c = candle.c
        intents: list[dict[str, object]] = []
        kind = rng.randrange(8)
        qty = f"{rng.uniform(0.001, 0.05):.5f}"
        if kind == 0:
            intents.append({"side": "BUY", "type": "MARKET", "quantity": qty})
        elif kind == 1:
            intents.append(
                {
                    "side": "BUY",
                    "type": "LIMIT",
                    "quantity": qty,
                    "price": f"{c * 0.99:.2f}",
                    "time_in_force": "GTC",
                }
            )
        elif kind == 2:
            intents.append(
                {
                    "side": "SELL",
                    "type": "LIMIT",
                    "quantity": qty,
                    "price": f"{c * 1.01:.2f}",
                    "time_in_force": rng.choice(["GTC", "IOC"]),
                }
            )
        elif kind == 3:
            intents.append(
                {
                    "side": "SELL",
                    "type": "STOP_LOSS_LIMIT",
                    "quantity": qty,
                    "stop_price": f"{c * 0.98:.2f}",
                    "price": f"{c * 0.975:.2f}",
                    "time_in_force": "GTC",
                }
            )
        elif kind == 4:
            intents.append(
                {
                    "side": "BUY",
                    "type": "STOP_LOSS",
                    "quantity": qty,
                    "trailing_delta": rng.randrange(10, 300),
                }
            )
        elif kind == 5:
            intents.append({"side": "BUY", "type": "MARKET", "quote_order_qty": "250"})
        elif kind == 6 and view.open_orders:
            intents.append({"cancel": rng.choice(view.open_orders).order_id})
        else:
            intents.append({"side": "BUY"})  # bad intent
        engine.submit(intents, candle)
        locked = engine.account.locked_by_asset()
        for asset in ("USDT", "BTC"):
            assert engine.wallet.balance(asset).locked == locked.get(asset, D("0")), (
                candle.t,
                asset,
            )
        assert all(b.free >= 0 for b in engine.wallet.balances())
    assert engine.matcher.ambiguous_candles >= 0
    assert engine.rejected_count > 0


def test_stop_limit_fill_on_trigger_candle_when_strictly_through() -> None:
    # Spec quirk to document: a trigger candle whose high is strictly through the resting limit
    # fills on that same candle (SELL limit 58900 with high 60100).
    candles = [cd(0, 60000, 60100, 59900, 60000), cd(1, 60000, 60100, 58950, 59000)]
    intent = {
        "side": "SELL",
        "type": "STOP_LOSS_LIMIT",
        "quantity": "0.01",
        "stop_price": "59000",
        "price": "58900",
        "time_in_force": "GTC",
    }
    r = run(candles, script({0: [intent]}), btc="1")
    # fix round 1: the trigger at 59000 is marketable against 58900, so it fills taker at once
    assert [(f.time, f.price) for f in r.fills] == [(1, D("58988.2"))]
