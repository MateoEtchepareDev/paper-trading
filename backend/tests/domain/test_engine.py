import random
from decimal import Decimal

from papertrading.domain.engine import BacktestSettings, Engine, run_backtest
from papertrading.domain.models import Candle

from .fixtures import BTCUSDT

D = Decimal
SYMBOLS = {"BTCUSDT": BTCUSDT}
BALANCES = {"USDT": D("100000"), "BTC": D("1")}


def candle(t: int, o: float, h: float, low: float, c: float, v: float = 1000.0) -> Candle:
    return Candle(t=t, o=o, h=h, l=low, c=c, v=v)


def settings() -> BacktestSettings:
    return BacktestSettings(symbol="BTCUSDT", initial_balances=BALANCES)


def random_walk(seed: int, n: int, start: float = 60000.0) -> list[Candle]:
    rng = random.Random(seed)
    candles: list[Candle] = []
    price = start
    for i in range(n):
        o = price
        c = o * (1 + rng.gauss(0, 0.002))
        high = max(o, c) * (1 + abs(rng.gauss(0, 0.001)))
        low = min(o, c) * (1 - abs(rng.gauss(0, 0.001)))
        candles.append(Candle(i * 60_000, o, high, low, c, rng.uniform(50, 150)))
        price = c
    return candles


def test_ac1_order_submitted_after_candle_n_fills_only_from_n_plus_1_on():
    engine = Engine(settings(), SYMBOLS)
    # candle N has low 90: a naive engine would fill a BUY LIMIT at 90 on N itself
    engine.process(candle(0, 100, 101, 90, 100))
    placed = engine.submit(
        [{"side": "BUY", "type": "LIMIT", "quantity": "1", "price": "90", "time_in_force": "GTC"}],
        candle(0, 100, 101, 90, 100),
    )
    assert len(placed) == 1
    view = engine.process(candle(1, 100, 101, 90, 95))  # low equal to 90 does not fill
    assert view.new_fills == []
    assert view.open_orders[0].order_id == placed[0].order_id
    view = engine.process(candle(2, 95, 96, 89.9, 92))
    assert len(view.new_fills) == 1
    assert view.new_fills[0].price == D("90")
    assert view.new_fills[0].is_maker is True


def test_ac6_invalid_intents_are_recorded_shown_next_view_and_run_continues():
    engine = Engine(settings(), SYMBOLS)
    c0 = candle(0, 100, 100, 100, 100)
    engine.process(c0)
    placed = engine.submit(
        [
            {"side": "XYZ", "type": "MARKET", "quantity": "1"},
            {
                "side": "BUY",
                "type": "LIMIT",
                "quantity": "0.000001",
                "price": "90",
                "time_in_force": "GTC",
            },
            {"side": "BUY", "type": "MARKET", "quantity": "1000"},
            {"cancel": 99},
            {"side": "BUY", "type": "LIMIT_MAKER", "quantity": "1", "price": "101"},
            {
                "side": "BUY",
                "type": "LIMIT",
                "quantity": "1",
                "price": "90",
                "time_in_force": "GTC",
            },
        ],
        c0,
    )
    assert [o.order_id for o in placed] == [1]
    assert engine.rejected_count == 5
    assert [e.code for e in engine.rejected] == [
        "order_shape",
        "filter_lot_size",
        "insufficient_balance",
        "order_not_found",
        "would_take",
    ]
    view = engine.process(candle(1, 100, 101, 89, 95))
    assert [e.code for e in view.rejected] == [e.code for e in engine.rejected]
    assert len(view.new_fills) == 1
    assert engine.process(candle(2, 95, 96, 94, 95)).rejected == []


def test_ac7_buy_and_hold_equity_matches_hand_formula():
    candles = random_walk(seed=7, n=1000)
    open1 = D(str(candles[1].o))
    close_last = D(str(candles[-1].c))

    def strategy(c: Candle, view: object) -> list[dict[str, object]]:
        return [{"side": "BUY", "type": "MARKET", "quantity": "0.5"}] if c.t == 0 else []

    result = run_backtest(candles, settings(), SYMBOLS, strategy)
    price = open1 * (D("1") + D("2") / D("10000"))  # open plus 2 bps slippage
    quote = D("100000") - price * D("0.5")  # 0.5 BTC bought at the open of candle 1
    base = D("1") + D("0.5") - D("0.5") * D("0.001")  # starting 1 BTC, fee taken in BTC
    expected = quote + base * close_last
    assert len(result.fills) == 1
    assert result.equity_curve[-1].equity - expected == D("0")
    assert result.ambiguous_candles == 0


def test_ac7_seeded_random_strategy_keeps_locked_funds_invariant_every_candle():
    rng = random.Random(42)
    candles = random_walk(seed=42, n=1000)
    engine = Engine(settings(), SYMBOLS)
    open_ids: list[int] = []

    def check() -> None:
        locked = engine.account.locked_by_asset()
        for asset in ("USDT", "BTC"):
            assert engine.wallet.balance(asset).locked == locked.get(asset, D("0"))

    for c in candles:
        view = engine.process(c)
        open_ids = [o.order_id for o in view.open_orders]
        check()
        intents = random_intents(rng, c, open_ids)
        engine.submit(intents, c)
        check()
    assert engine.rejected_count > 0
    assert len(engine.equity_curve) == 1000


def random_intents(rng: random.Random, c: Candle, open_ids: list[int]) -> list[dict[str, object]]:
    intents: list[dict[str, object]] = []
    for _ in range(rng.randint(0, 2)):
        if open_ids and rng.random() < 0.2:
            intents.append({"cancel": rng.choice(open_ids)})
            continue
        side = rng.choice(["BUY", "SELL"])
        kind = rng.choice(["MARKET", "LIMIT", "LIMIT_MAKER", "STOP_LOSS", "TAKE_PROFIT_LIMIT"])
        qty = str(round(rng.uniform(0.001, 0.05), 3))
        price = str(round(c.c * rng.uniform(0.98, 1.02), 2))
        stop = str(round(c.c * (0.97 if side == "SELL" else 1.03), 2))
        intent: dict[str, object] = {"side": side, "type": kind, "quantity": qty}
        if kind in ("LIMIT", "LIMIT_MAKER", "TAKE_PROFIT_LIMIT"):
            intent["price"] = price
        if kind in ("LIMIT", "TAKE_PROFIT_LIMIT"):
            intent["time_in_force"] = rng.choice(["GTC", "IOC"])
        if kind in ("STOP_LOSS", "TAKE_PROFIT_LIMIT"):
            intent["stop_price"] = stop
        intents.append(intent)
    return intents


def test_oco_intent_through_run_backtest_stop_wins_and_counts_ambiguity():
    candles = [candle(0, 100, 100, 100, 100), candle(1, 100, 111, 94, 100)]
    legs = {
        "above": {"side": "SELL", "type": "LIMIT_MAKER", "quantity": "1", "price": "110"},
        "below": {"side": "SELL", "type": "STOP_LOSS", "quantity": "1", "stop_price": "95"},
    }

    def strategy(c: Candle, view: object) -> list[dict[str, object]]:
        return [{"oco": legs}] if c.t == 0 else []

    result = run_backtest(candles, settings(), SYMBOLS, strategy)
    assert [(f.order_id, f.price, f.is_maker) for f in result.fills] == [(2, D("94.981"), False)]
    assert result.ambiguous_candles == 1
    statuses = {o.order_id: o.status.value for o in result.orders}
    assert statuses == {1: "EXPIRED", 2: "FILLED"}
    assert result.rejected == []


def test_oco_intent_stop_limit_leg_fills_taker_at_stop_on_trigger_candle():
    candles = [candle(0, 100, 100, 100, 100), candle(1, 100, 111, 94, 100)]
    legs = {
        "above": {"side": "SELL", "type": "LIMIT_MAKER", "quantity": "1", "price": "110"},
        "below": {
            "side": "SELL",
            "type": "STOP_LOSS_LIMIT",
            "quantity": "1",
            "stop_price": "95",
            "price": "94",
            "time_in_force": "GTC",
        },
    }

    def strategy(c: Candle, view: object) -> list[dict[str, object]]:
        return [{"oco": legs}] if c.t == 0 else []

    result = run_backtest(candles, settings(), SYMBOLS, strategy)
    assert [(f.order_id, f.price, f.is_maker) for f in result.fills] == [(2, D("94.981"), False)]
    assert result.ambiguous_candles == 1
