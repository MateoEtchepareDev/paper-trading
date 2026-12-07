import re
from decimal import Decimal
from typing import Any

import numpy as np
import pytest
from support import EXAMPLES_DIR, GUIDE_PATH, SYMBOL, generated_candles, portfolio

from pt_sandbox.loader import load_strategy
from pt_sandbox.runner import Runtime
from pt_sdk import Context
from pt_sdk.context import MAX_LOG_LINES, Bars, Session, StrategyError, Symbol

STEP = Decimal("0.00001")


def make_ctx(
    closes: list[float],
    *,
    pos: float = 0.0,
    cash: float = 1000.0,
    open_orders: list[dict[str, Any]] | None = None,
) -> tuple[Context, Session]:
    count = len(closes)
    values = np.array(closes)
    bars = Bars(
        time=np.arange(count, dtype=np.int64) * 3_600_000,
        open=values,
        high=values,
        low=values,
        close=values,
        volume=np.ones(count),
    )
    session = Session()
    view = portfolio(position=pos, cash=cash) | {"open_orders": open_orders or []}
    return Context(Symbol.from_dict(SYMBOL), bars, view, session), session


def intent_of(session: Session) -> dict[str, Any]:
    assert len(session.intents) == 1
    return session.intents[0]


def test_percent_buy_is_rounded_down_to_step() -> None:
    ctx, session = make_ctx([123.456789])

    ctx.buy(percent=95)

    quantity = Decimal(intent_of(session)["quantity"])
    assert quantity % STEP == 0
    assert quantity * Decimal("123.456789") <= Decimal("950")
    assert intent_of(session)["quantity"] == "7.69500"


def test_percent_sell_uses_position_rounded_down() -> None:
    ctx, session = make_ctx([50.0], pos=2.123456789)

    ctx.sell(percent=50)

    assert intent_of(session) == {
        "side": "SELL",
        "type": "MARKET",
        "client_order_id": "s1",
        "quantity": "1.06172",
    }


def test_quote_buy_is_market_and_rounded_down() -> None:
    ctx, session = make_ctx([10.0])

    ctx.buy(quote=12.345678901)

    intent = intent_of(session)
    assert intent["type"] == "MARKET"
    assert intent["quote_order_qty"] == "12.34567890"


@pytest.mark.parametrize(
    ("kwargs", "expected_type"),
    [
        ({"quantity": 1}, "MARKET"),
        ({"quantity": 1, "price": 90}, "LIMIT"),
        ({"quantity": 1, "price": 90, "maker": True}, "LIMIT_MAKER"),
        ({"quantity": 1, "stop": 90}, "STOP_LOSS"),
        ({"quantity": 1, "stop": 90, "price": 89}, "STOP_LOSS_LIMIT"),
        ({"quantity": 1, "take_profit": 110}, "TAKE_PROFIT"),
        ({"quantity": 1, "take_profit": 110, "price": 111}, "TAKE_PROFIT_LIMIT"),
        ({"quantity": 1, "trailing": 100}, "STOP_LOSS"),
    ],
)
def test_order_type_follows_arguments(kwargs: dict[str, Any], expected_type: str) -> None:
    ctx, session = make_ctx([100.0])

    ctx.sell(**kwargs)

    assert intent_of(session)["type"] == expected_type


def test_limit_orders_default_to_gtc_and_carry_strings() -> None:
    ctx, session = make_ctx([100.0])

    ctx.buy(quantity=0.5, price=99.5)

    intent = intent_of(session)
    assert intent["price"] == "99.5"
    assert intent["quantity"] == "0.5"
    assert intent["time_in_force"] == "GTC"


@pytest.mark.parametrize(
    ("call", "hint_fragment"),
    [
        (lambda c: c.buy(quantity=1, percent=50), "exactly one"),
        (lambda c: c.buy(), "exactly one"),
        (lambda c: c.sell(quote=10), "market buys"),
        (lambda c: c.buy(quote=10, price=99), "market buys"),
        (lambda c: c.buy(percent=150), "out of range"),
        (lambda c: c.buy(quantity=1, maker=True), "maker=True needs price"),
        (lambda c: c.buy(quantity=1, tif="IOC"), "tif="),
        (lambda c: c.buy(percent=0.000001), "rounds to zero"),
    ],
)
def test_bad_order_arguments_are_order_args(call: Any, hint_fragment: str) -> None:
    ctx, _ = make_ctx([100.0])

    with pytest.raises(StrategyError) as info:
        call(ctx)

    assert info.value.code == "order_args"
    assert info.value.hint is not None
    assert hint_fragment in info.value.hint or hint_fragment in info.value.message


def test_cancel_maps_local_id_to_engine_order_id() -> None:
    ctx, session = make_ctx([100.0], open_orders=[{"order_id": 77, "client_order_id": "s1"}])

    ctx.cancel("s1")

    assert session.intents == [{"cancel": 77}]


def test_cancel_all_cancels_every_open_order() -> None:
    orders = [{"order_id": 1, "client_order_id": "a"}, {"order_id": 2, "client_order_id": "b"}]
    ctx, session = make_ctx([100.0], open_orders=orders)

    ctx.cancel_all()

    assert session.intents == [{"cancel": 1}, {"cancel": 2}]


def test_logs_are_capped_per_run() -> None:
    ctx, session = make_ctx([100.0])

    for index in range(MAX_LOG_LINES + 50):
        ctx.log(index)

    assert len(session.logs) == MAX_LOG_LINES


def test_df_matches_arrays_and_is_utc_indexed() -> None:
    ctx, _ = make_ctx([1.0, 2.0, 3.0])

    frame = ctx.df()

    assert list(frame["close"]) == [1.0, 2.0, 3.0]
    assert frame.index.dtype.name.startswith("datetime64") and "UTC" in str(frame.index.dtype)
    assert frame.index[1].hour == 1


LOOKAHEAD = """
from pt_sdk import Context, Strategy

class Recorder(Strategy):
    warmup = 1

    def on_candle(self, ctx: Context) -> None:
        ctx.state.setdefault("seen", []).append((ctx.time, len(ctx.close), float(ctx.close[-1])))
        ctx.log(ctx.time)
"""


def test_arrays_never_contain_later_candles() -> None:
    strategy = load_strategy(LOOKAHEAD, {})
    runtime = Runtime(strategy, Symbol.from_dict(SYMBOL), max_lookback=5)
    candles = generated_candles(8)

    for candle in candles:
        orders = runtime.step(candle)
        assert orders.logs == [str(candle.t)]

    seen = runtime._session.state["seen"]
    assert [entry[0] for entry in seen] == [c.t for c in candles]
    assert [entry[1] for entry in seen] == [1, 2, 3, 4, 5, 5, 5, 5]
    assert [entry[2] for entry in seen] == [c.c for c in candles]


def test_examples_make_valid_sized_intents_over_300_candles() -> None:
    for name in ("sma_cross", "rsi_mean_reversion"):
        code = (EXAMPLES_DIR / f"{name}.py").read_text(encoding="utf-8")
        strategy = load_strategy(code, {})
        runtime = Runtime(strategy, Symbol.from_dict(SYMBOL), max_lookback=500)
        intents: list[dict[str, Any]] = []
        candles = generated_candles(300)
        for candle in candles:
            intents.extend(runtime.step(candle).intents)

        assert intents, name
        for intent in intents:
            if "quantity" in intent:
                assert Decimal(intent["quantity"]) % STEP == 0, name


def test_on_start_intents_go_out_with_the_first_candle() -> None:
    code = """
from pt_sdk import Context, Strategy

class Starter(Strategy):
    warmup = 1

    def on_start(self, ctx: Context) -> None:
        ctx.log("starting")

    def on_candle(self, ctx: Context) -> None:
        return None
"""
    runtime = Runtime(load_strategy(code, {}), Symbol.from_dict(SYMBOL), max_lookback=10)
    runtime.start([])

    first = runtime.step(generated_candles(1)[0])

    assert first.logs == ["starting"]


def test_guide_only_uses_names_that_exist_on_context() -> None:
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    names = set(re.findall(r"\bctx\.([A-Za-z_]\w*)", guide))
    known = set(Context.__annotations__) | {
        name for name in dir(Context) if not name.startswith("_")
    }

    assert names, "the guide should mention ctx fields"
    assert names <= known, sorted(names - known)


def test_guide_is_under_2500_words() -> None:
    words = GUIDE_PATH.read_text(encoding="utf-8").split()

    assert len(words) < 2500


def test_stop_and_take_profit_make_one_sell_oco() -> None:
    ctx, session = make_ctx([100.0], pos=2.0)

    local_id = ctx.sell(percent=100, stop=90, take_profit=110)

    assert len(session.intents) == 1
    legs = session.intents[0]["oco"]
    assert legs["above"]["type"] == "LIMIT_MAKER"
    assert legs["above"]["price"] == "110"
    assert legs["below"]["type"] == "STOP_LOSS"
    assert legs["below"]["stop_price"] == "90"
    assert legs["above"]["quantity"] == legs["below"]["quantity"]
    assert local_id == "s1"


def test_buy_oco_puts_stop_above_and_take_profit_below() -> None:
    ctx, session = make_ctx([100.0], pos=0.0)

    ctx.buy(quantity=1, stop=110, take_profit=90)

    legs = session.intents[0]["oco"]
    assert legs["above"]["type"] == "STOP_LOSS"
    assert legs["below"]["type"] == "LIMIT_MAKER"


def test_oco_with_price_makes_the_stop_leg_a_stop_limit() -> None:
    ctx, session = make_ctx([100.0])

    ctx.sell(quantity=1, stop=90, price=89.5, take_profit=110)

    stop_leg = session.intents[0]["oco"]["below"]
    assert stop_leg["type"] == "STOP_LOSS_LIMIT"
    assert stop_leg["price"] == "89.5"
    assert stop_leg["time_in_force"] == "GTC"


@pytest.mark.parametrize(("side", "stop", "take_profit"), [("SELL", 90, 80), ("BUY", 90, 110)])
def test_oco_with_prices_on_the_wrong_side_is_order_args(
    side: str, stop: float, take_profit: float
) -> None:
    ctx, _ = make_ctx([100.0])
    call = ctx.sell if side == "SELL" else ctx.buy

    with pytest.raises(StrategyError) as info:
        call(quantity=1, stop=stop, take_profit=take_profit)

    assert info.value.code == "order_args"
    assert info.value.hint


def test_trailing_with_oco_prices_is_order_args() -> None:
    ctx, _ = make_ctx([100.0])

    with pytest.raises(StrategyError) as info:
        ctx.sell(quantity=1, stop=90, take_profit=110, trailing=100)

    assert info.value.code == "order_args"


def test_maker_with_stop_is_order_args_not_a_stray_stop() -> None:
    ctx, session = make_ctx([100.0])

    with pytest.raises(StrategyError) as info:
        ctx.sell(quantity=0.01, maker=True, price=150, stop=120)

    assert info.value.code == "order_args"
    assert info.value.message == "maker=True only works with price= alone"
    assert session.intents == []


def test_maker_with_tif_names_the_real_problem() -> None:
    ctx, _ = make_ctx([100.0])

    with pytest.raises(StrategyError) as info:
        ctx.buy(quantity=1, price=99, maker=True, tif="GTC")

    assert "LIMIT_MAKER" in info.value.message
    assert "price=" not in info.value.message


def test_quantity_below_min_qty_or_notional_is_order_args_with_minimum() -> None:
    ctx, session = make_ctx([100.0])

    with pytest.raises(StrategyError) as info:
        ctx.buy(quantity=0.00001)

    assert info.value.code == "order_args"
    assert "0.05" in (info.value.hint or "")
    assert session.intents == []


def test_percent_below_min_notional_is_order_args() -> None:
    ctx, _ = make_ctx([100.0], cash=2.0)

    with pytest.raises(StrategyError) as info:
        ctx.buy(percent=50)

    assert info.value.code == "order_args"


def test_quote_below_min_notional_is_order_args() -> None:
    ctx, _ = make_ctx([100.0])

    with pytest.raises(StrategyError) as info:
        ctx.buy(quote=1)

    assert info.value.code == "order_args"


def test_cancel_by_local_id_cancels_both_oco_legs() -> None:
    orders = [
        {"order_id": 11, "client_order_id": "s1-stop"},
        {"order_id": 12, "client_order_id": "s1-take"},
        {"order_id": 13, "client_order_id": "s10"},
    ]
    ctx, session = make_ctx([100.0], open_orders=orders)

    ctx.cancel("s1")

    assert session.intents == [{"cancel": 11}, {"cancel": 12}]


def test_percent_sell_uses_free_base_not_locked() -> None:
    values = np.array([100.0])
    bars = Bars(
        time=np.zeros(1, dtype=np.int64),
        open=values,
        high=values,
        low=values,
        close=values,
        volume=np.ones(1),
    )
    session = Session()
    view = portfolio(position=2.0, cash=0.0) | {"base_free": 0.5, "open_orders": []}
    ctx = Context(Symbol.from_dict(SYMBOL), bars, view, session)

    ctx.sell(percent=100)

    assert ctx.position_free == 0.5
    assert intent_of(session)["quantity"] == "0.5"


def test_cancel_all_then_percent_sell_in_the_same_candle_uses_the_released_base() -> None:
    values = np.array([100.0])
    bars = Bars(
        time=np.zeros(1, dtype=np.int64),
        open=values,
        high=values,
        low=values,
        close=values,
        volume=np.ones(1),
    )
    session = Session()
    stop = {"order_id": 7, "side": "SELL", "orig_qty": "0.5", "executed_qty": "0", "price": None}
    view = portfolio(position=0.5, cash=0.0) | {"base_free": 0.0, "open_orders": [stop]}
    ctx = Context(Symbol.from_dict(SYMBOL), bars, view, session)

    ctx.cancel_all()
    ctx.sell(percent=100)

    assert session.intents[0] == {"cancel": 7}
    assert session.intents[1]["quantity"] == "0.5"
