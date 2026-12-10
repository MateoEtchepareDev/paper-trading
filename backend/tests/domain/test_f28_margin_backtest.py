"""F28 phase A margin backtests: the spot margin account on the engine's candles. Every number is
worked by hand. Rates: hourly 0.01% (0.0001), liquidation fee 2%. The 3x isolated terms: margin
call level 1.2, liquidation level 1.18. Fees and slippage are zero, so fills are at the open.
"""

from decimal import Decimal

from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.margin import (
    KIND_BORROW,
    KIND_IN,
    KIND_TICK,
    MarginAccount,
    MarginCommand,
    MarginTerms,
    apply_command,
    terms_for,
)
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.domain.models import Candle

from .fixtures import BTCUSDT

D = Decimal
SYMBOLS = {"BTCUSDT": BTCUSDT}
MIN = 60_000
HOUR = 60 * MIN
PRICE = 50_000.0


def terms() -> MarginTerms:
    rules = default_margin_rules()
    return terms_for(MarginMode.ISOLATED, rules.tier(MarginMode.ISOLATED, 3), rules, "BTCUSDT")


def engine(quote: str = "1000") -> Engine:
    settings = BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={"USDT": D(quote), "BTC": D(0)},
        fees=FeeSchedule(maker=D(0), taker=D(0)),
        slippage_bps=D(0),
        margin=terms(),
    )
    return Engine(settings, SYMBOLS)


def flat(t: int, price: float = PRICE) -> Candle:
    return Candle(t=t, o=price, h=price, l=price, c=price, v=1.0)


def buy(qty: str) -> dict[str, object]:
    return {"side": "BUY", "type": "MARKET", "quantity": qty}


def run(eng: Engine, candles: list[Candle], orders: dict[int, list[dict[str, object]]]) -> None:
    for i, candle in enumerate(candles):
        eng.process(candle)
        eng.submit(orders.get(i, []), candle)


def test_a_leveraged_long_borrows_the_gap_and_holds_it_at_3x() -> None:
    # 1,000 USDT own. Buy 0.06 BTC at 50,000 = 3,000 USDT, locked with the 1.05 buffer as 3,150.
    # The gap 3,150 - 1,000 = 2,150 is borrowed at once. The fill at the next open takes 3,000
    # (no fees), so the wallet ends with 0.06 BTC and 150 USDT free.
    eng = engine()
    candles = [flat(k * MIN) for k in range(3)]
    run(eng, candles, {0: [buy("0.06")]})
    assert eng.wallet.balance("BTC").total == D("0.06")
    assert eng.wallet.balance("USDT").total == D("150")
    assert eng.margin is not None
    assert eng.margin.account.loans["USDT"].principal == D("2150")
    # Level 3,150 / 2,150.2 (one hour charged) is above the margin call 1.2: no liquidation.
    assert eng.margin.liquidations == 0


def test_interest_over_24_hours_is_4_80_usdt() -> None:
    # Loan 2,150 at 0.0001 an hour, 24 whole hours after the order: 2,150 x 0.0001 x 24 = 5.16.
    # Equity at the close: 0.06 x 50,000 + 150 USDT = 3,150 assets less 2,150 + 5.16 debt = 994.84,
    # which is the 1,000 own less the interest 5.16 and the 150 kept back from the buffer.
    eng = engine()
    candles = [flat(k * MIN) for k in range(24 * 60 + 1)]
    run(eng, candles, {0: [buy("0.06")]})
    assert eng.margin is not None
    assert eng.margin.account.interest_charged == D("5.16")
    assert eng.margin.account.loans["USDT"].interest == D("5.16")
    assert eng.equity_curve[-1].equity == D("994.84")


def test_a_liquidation_sells_at_the_candle_low_and_returns_the_rest() -> None:
    # Filled at 50,000 on the second candle. Any part of an hour is charged in full, so at minute 1
    # the debt is 2,150 + 0.215 = 2,150.215. Minute 2 has a low of 39,000: assets are
    # 0.06 x 39,000 + 150 = 2,490; level 2,490 / 2,150.215 = 1.1580, at or under the liquidation
    # level 1.18. Proceeds 2,490; debt 2,150.215; fee 2% of the debt = 43.0043; returned
    # 2,490 - 2,150.215 - 43.0043 = 296.7807 USDT.
    eng = engine()
    low = Candle(t=2 * MIN, o=PRICE, h=PRICE, l=39_000.0, c=39_500.0, v=1.0)
    candles = [flat(0), flat(MIN), low]
    run(eng, candles, {0: [buy("0.06")]})
    assert eng.margin is not None
    assert eng.margin.liquidations == 1
    assert eng.margin.account.loans == {}
    assert eng.wallet.balance("BTC").total == D("0")
    assert eng.wallet.balance("USDT").total == D("296.7807")
    assert eng.equity_curve[-1].equity == D("296.7807")


def test_an_order_that_takes_the_level_under_the_margin_call_is_refused() -> None:
    # Buy 0.2 BTC = 10,000 USDT, locked as 10,500: borrow 9,500. The level 10,500 / 9,500 = 1.105
    # is under the margin call 1.2, so the borrow is refused and the wallet keeps its 1,000 USDT.
    eng = engine()
    run(eng, [flat(0), flat(MIN)], {0: [buy("0.2")]})
    assert len(eng.rejected) == 1
    assert eng.wallet.balance("USDT").total == D("1000")
    assert eng.wallet.balance("BTC").total == D("0")


def test_a_margin_run_takes_single_orders_only() -> None:
    # An OCO is refused as a shape error; nothing is borrowed.
    eng = engine()
    oco: dict[str, object] = {"oco": {"above": {}, "below": {}}}
    run(eng, [flat(0), flat(MIN)], {0: [oco]})
    assert len(eng.rejected) == 1
    assert eng.margin is not None
    assert eng.margin.account.loans == {}


def test_the_backtest_equals_the_live_account_on_the_same_prices() -> None:
    # The live margin service applies the same commands (open, transfer in, borrow, ticks) through
    # apply_command. Replayed here at 10-minute ticks on a flat 50,000: the interest is 5.16 and
    # the level 3,150 / 2,155.16 in both, as in the candle run over 24 hours.
    eng = engine()
    run(eng, [flat(k * MIN) for k in range(24 * 60 + 1)], {0: [buy("0.06")]})
    assert eng.margin is not None
    prices = {"BTC": D(50_000)}
    acc = MarginAccount(terms())
    acc = apply_command(acc, MarginCommand(KIND_IN, 0, "USDT", D(1000))).account
    acc = apply_command(acc, MarginCommand(KIND_BORROW, 0, "USDT", D(2150), prices)).account
    for k in range(1, 24 * 6 + 1):
        acc = apply_command(acc, MarginCommand(KIND_TICK, k * 10 * MIN, prices=prices)).account
    assert acc.interest_charged == eng.margin.account.interest_charged == D("5.16")
    assert acc.loans["USDT"] == eng.margin.account.loans["USDT"]
    assert acc.level(prices) == eng.margin.account.level(prices) == D("3150") / D("2155.16")
