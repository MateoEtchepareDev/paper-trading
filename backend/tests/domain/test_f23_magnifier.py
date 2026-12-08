"""F23 bar magnifier, engine level. Hand-computed numbers (BTCUSDT fixture, slippage 0, fee 0.1%).

Story: a BUY MARKET of 0.1 BTC placed on hour 0 fills at hour 1's open (60000). The fee is taken
in BTC: 0.1 * 0.001 = 0.0001, so 0.0999 BTC is held. On hour 1 an OCO sell of 0.0999 is placed:
a LIMIT_MAKER at 61000 (the target) and a STOP_LOSS at 59000 (the stop). Hour 2 is the ambiguous
candle: its high (above 61000) and its low (below 59000) both reach the two legs.

Cash after the buy: 10000 - 0.1 * 60000 = 4000 USDT.
Stop fill (worse outcome): 0.0999 * 59000 = 5894.1 USDT, fee 5894.1 * 0.001 = 5.8941 USDT,
  cash 4000 + 5894.1 - 5.8941 = 9888.2059 USDT.
Target fill (maker): 0.0999 * 61000 = 6093.9 USDT, fee 6.0939 USDT,
  cash 4000 + 6093.9 - 6.0939 = 10087.8061 USDT.
Stop fill at a gap: the small candle opens at 58500 (below the stop), so it fills at 58500:
  0.0999 * 58500 = 5844.15 USDT, fee 5.84415 USDT, cash 4000 + 5844.15 - 5.84415 = 9838.30585.
"""

from decimal import Decimal

from papertrading.domain.engine import BacktestSettings, Engine
from papertrading.domain.engine.magnifier import (
    complete_blocks,
    contiguous_blocks,
    resolve_pair,
    smaller_timeframe,
)
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.models import Candle, OrderType

from .fixtures import BTCUSDT

D = Decimal
SYMBOLS = {"BTCUSDT": BTCUSDT}
HOUR = 3_600_000
MIN = 60_000
H0, H1, H2 = 0, HOUR, 2 * HOUR
OCO = {
    "oco": {
        "above": {"side": "SELL", "type": "LIMIT_MAKER", "quantity": "0.0999", "price": "61000"},
        "below": {
            "side": "SELL",
            "type": "STOP_LOSS",
            "quantity": "0.0999",
            "stop_price": "59000",
        },
    }
}


def candle(t: int, o: float, h: float, low: float, c: float) -> Candle:
    return Candle(t=t, o=o, h=h, l=low, c=c, v=1000.0)


def settings() -> BacktestSettings:
    return BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={"USDT": D("10000"), "BTC": D("0")},
        slippage_bps=D("0"),
    )


def flat(t: int) -> Candle:
    return candle(t, 60000, 60000, 60000, 60000)


def run_story(
    hour2: Candle,
    smalls: tuple[Candle, ...] | None,
    magnified: bool,
) -> tuple[Engine, PortfolioView]:
    """Buy on hour 0, place the OCO on hour 1, then process hour 2 (the ambiguous candle)."""
    small_map = {H2: smalls} if smalls is not None else {}
    engine = Engine(settings(), SYMBOLS, small_map if magnified else None)
    engine.process(flat(H0))
    engine.submit([{"side": "BUY", "type": "MARKET", "quantity": "0.1"}], flat(H0))
    engine.process(flat(H1))
    placed = engine.submit([OCO], flat(H1))
    assert len(placed) == 2
    return engine, engine.process(hour2)


def test_ac1_target_first_in_small_candles_fills_the_target_when_magnifier_on() -> None:
    # 1m candles: the first one stays inside (60000..61000 and above 59000); the second's high is
    # 61200, so the target is reached first, at its own price 61000 as maker.
    smalls = (
        candle(H2, 60000, 60500, 59800, 60400),
        candle(H2 + MIN, 60400, 61200, 60100, 61000),
    )
    engine, view = run_story(candle(H2, 60000, 62000, 58000, 60500), smalls, True)
    assert len(view.new_fills) == 1
    fill = view.new_fills[0]
    assert fill.price == D("61000") and fill.is_maker is True
    assert fill.qty == D("0.0999")
    assert fill.commission == D("6.0939")  # 6093.9 * 0.001, in USDT
    assert view.quote_free == D("10087.8061")  # 4000 + 6093.9 - 6.0939
    assert engine.matcher.ambiguous_candles == 1
    assert engine.matcher.magnifier_resolved == 1


def test_ac1_same_candle_with_magnifier_off_the_stop_fills() -> None:
    # Without the magnifier the worse outcome is kept: the stop at 59000 as taker.
    engine, view = run_story(candle(H2, 60000, 62000, 58000, 60500), None, False)
    assert len(view.new_fills) == 1
    fill = view.new_fills[0]
    assert fill.price == D("59000") and fill.is_maker is False
    assert fill.commission == D("5.8941")  # 5894.1 * 0.001
    assert view.quote_free == D("9888.2059")  # 4000 + 5894.1 - 5.8941
    assert engine.matcher.magnifier_resolved == 0


def test_ac1_stop_first_in_small_candles_fills_the_stop_either_way() -> None:
    smalls = (candle(H2, 60000, 60200, 58500, 59500),)
    engine, view = run_story(candle(H2, 60000, 62000, 58000, 60500), smalls, True)
    assert len(view.new_fills) == 1
    assert view.new_fills[0].price == D("59000")
    assert view.quote_free == D("9888.2059")
    assert engine.matcher.magnifier_resolved == 1


def test_ac1_stop_gap_inside_a_small_candle_fills_at_that_small_open() -> None:
    # The first small candle opens at 58500, through the stop: the gap rule fills at the open.
    smalls = (candle(H2, 58500, 58600, 58400, 58450),)
    _, view = run_story(candle(H2, 60000, 62000, 58000, 60500), smalls, True)
    assert view.new_fills[0].price == D("58500")
    assert view.new_fills[0].commission == D("5.84415")
    assert view.quote_free == D("9838.30585")  # 4000 + 5844.15 - 5.84415


def test_ac2_both_legs_inside_one_minute_candle_stay_ambiguous_and_the_worse_leg_fills() -> None:
    # One 1m candle reaches 62000 and 58000: still ambiguous, the stop (worse) fills and counts.
    smalls = (candle(H2, 60000, 62000, 58000, 60500),)
    engine, view = run_story(candle(H2, 60000, 62000, 58000, 60500), smalls, True)
    assert view.new_fills[0].price == D("59000")
    assert view.quote_free == D("9888.2059")
    assert engine.matcher.ambiguous_candles == 1
    assert engine.matcher.magnifier_still_ambiguous == 1
    assert engine.matcher.magnifier_resolved == 0
    assert engine.matcher.magnifier_missing == 0


def test_ac3_missing_small_candles_fall_back_to_the_worse_outcome_and_count() -> None:
    engine, view = run_story(candle(H2, 60000, 62000, 58000, 60500), None, True)
    assert view.new_fills[0].price == D("59000")
    assert engine.matcher.ambiguous_candles == 1
    assert engine.matcher.magnifier_missing == 1


def test_ac4_no_ambiguous_candle_means_the_same_fills_and_curve_with_magnifier_on_or_off() -> None:
    def run(magnified: bool) -> tuple[list[object], list[object]]:
        small_map: dict[int, tuple[Candle, ...]] = {}
        engine = Engine(settings(), SYMBOLS, small_map if magnified else None)
        engine.process(flat(H0))
        engine.submit([{"side": "BUY", "type": "MARKET", "quantity": "0.1"}], flat(H0))
        for t in (H1, H2, 3 * HOUR):
            engine.process(candle(t, 60000, 60100, 59900, 60000))
        return list(engine.account.fills()), list(engine.equity_curve)

    assert run(True) == run(False)


def test_ac5_candles_and_stop_first_views_are_identical_with_the_setting_on_and_off() -> None:
    """The strategy gets the same candles, and the same views, when the stop fills either way."""
    smalls = (candle(H2, 60000, 60200, 58500, 59500),)
    hour2 = candle(H2, 60000, 62000, 58000, 60500)

    def views(magnified: bool) -> list[PortfolioView]:
        small_map = {H2: smalls} if magnified else None
        engine = Engine(settings(), SYMBOLS, small_map)
        seen = [engine.process(flat(H0))]
        engine.submit([{"side": "BUY", "type": "MARKET", "quantity": "0.1"}], flat(H0))
        seen.append(engine.process(flat(H1)))
        engine.submit([OCO], flat(H1))
        seen.append(engine.process(hour2))
        seen.append(engine.process(candle(3 * HOUR, 60000, 60000, 60000, 60000)))
        return seen

    assert views(True) == views(False)


def test_resolver_returns_the_first_leg_or_no_trigger() -> None:
    engine = Engine(settings(), SYMBOLS)
    engine.process(flat(H0))
    engine.submit([{"side": "BUY", "type": "MARKET", "quantity": "0.1"}], flat(H0))
    engine.process(flat(H1))
    engine.submit([OCO], flat(H1))
    limit = next(o for o in engine.account.open_orders() if o.type is OrderType.LIMIT_MAKER)
    rising = (candle(H2, 60000, 61500, 60000, 61000),)
    answer = resolve_pair(limit, rising, lambda _: None)
    assert (answer.winner, answer.reason) == ("limit", "resolved")
    quiet = (candle(H2, 60000, 60500, 60000, 60100),)
    nothing = resolve_pair(limit, quiet, lambda _: None)
    assert (nothing.winner, nothing.reason) == (None, "no_trigger")


def test_timeframe_map_and_block_helpers() -> None:
    assert smaller_timeframe("1h") == "1m"
    assert smaller_timeframe("4h") == "5m"
    assert smaller_timeframe("1d") == "15m"
    assert smaller_timeframe("15m") == "1m"
    assert smaller_timeframe("5m") == "1m"
    assert smaller_timeframe("1m") is None
    # hours 2, 3 and 7 make two blocks; a block ends at the last hour's end
    assert contiguous_blocks([H2, 3 * HOUR, 7 * HOUR], HOUR) == [
        (H2, 4 * HOUR),
        (7 * HOUR, 8 * HOUR),
    ]
    minutes = [candle(H2 + k * MIN, 1, 1, 1, 1) for k in range(60)]
    found = complete_blocks(minutes[:59], [H2], HOUR, MIN)
    assert H2 not in found  # one minute missing: left out, so the matcher counts it as missing
    assert len(complete_blocks(minutes, [H2], HOUR, MIN)[H2]) == 60
