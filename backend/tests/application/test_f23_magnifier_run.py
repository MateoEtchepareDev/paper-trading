"""F23 bar magnifier through the backtest run: data step, fetch counts, metrics, notes.

Hand-computed numbers. Fees are zero and slippage 0, so cash moves only by price times quantity.
Strategy: buy 0.1 BTC at 60000 every 10 candles (fills at the next open), then an OCO sell of the
held quantity: a target at 61000 and a stop at 59000.

The ambiguous candles are the ones with high 62000 and low 58000 (both legs reached), at candle
offsets 2 and 12 from the start (two contiguous blocks, so two ranged fetches of 1m candles).

Per cycle, with the 1h candles:
- target at 61000 (magnifier on, small candles show the target first): cash +100 (6100 - 6000);
- stop at 59000 (worse outcome, or stop first in the small candles): cash -100 (5900 - 6000);
- stop at a small candle's open of 58500 (gap): cash -150 (5850 - 6000).
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

from domain.fixtures import BTCUSDT

from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from papertrading.application.guard import attempt_key
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS, SandboxSession
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRegistry, RunStatus
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle

D = Decimal
HOUR = TIMEFRAME_MS["1h"]
MIN = TIMEFRAME_MS["1m"]
WARM = 500
SIM = 60
T0 = 1_700_000_000_000 // HOUR * HOUR
START = T0 + WARM * HOUR
END = START + SIM * HOUR
NOW = END + 10 * HOUR
SYMBOLS = {"BTCUSDT": BTCUSDT}
Decide = Callable[[Candle, PortfolioView], list[dict[str, Any]]]
FLAT = (60000.0, 60000.0, 60000.0, 60000.0)


class ZeroFeeSource(FakeSource):
    async def fetch_fees(self) -> dict[str, FeeSchedule]:
        return {symbol: FeeSchedule(maker=D("0"), taker=D("0")) for symbol in self.symbols_info}


def hour_bars(amb_offsets: set[int]) -> list[Candle]:
    """Hourly candles from T0. Offsets are counted from START (the first simulated candle)."""
    out: list[Candle] = []
    for i in range(WARM + SIM):
        t = T0 + i * HOUR
        k = i - WARM
        if k in amb_offsets:
            out.append(Candle(t, 60000.0, 62000.0, 58000.0, 60500.0, 10.0))
        else:
            out.append(Candle(t, *FLAT, 10.0))
    return out


MODES: dict[str, list[tuple[float, float, float, float]]] = {
    # (open, high, low, close) of the minutes that differ from flat, in order
    "target": [(60000, 60500, 59800, 60400), (60400, 61200, 60100, 61000)],
    "stop": [(60000, 60200, 58500, 59500)],
    "gap": [(58500, 58600, 58400, 58450)],
    "both": [(60000, 62000, 58000, 60500)],
}


def minute_bars(amb_offsets: set[int], modes: Mapping[int, str]) -> list[Candle]:
    """1m candles for each ambiguous hour: 60 of them (complete), the first few shaped by mode.
    An hour listed in no mode has no 1m candles at all (missing)."""
    out: list[Candle] = []
    for k in sorted(amb_offsets):
        if k not in modes:
            continue
        hour_start = START + k * HOUR
        shaped = MODES[modes[k]]
        for m in range(60):
            t = hour_start + m * MIN
            if m < len(shaped):
                o, h, low, c = shaped[m]
            else:
                o, h, low, c = FLAT
            out.append(Candle(t, o, h, low, c, 5.0))
    return out


def decide_for(step: int) -> Decide:
    """Counts candles from the first one the session sees (the first simulated candle)."""
    origin: list[int] = []

    def decide(candle: Candle, view: PortfolioView) -> list[dict[str, Any]]:
        if not origin:
            origin.append(candle.t)
        k = (candle.t - origin[0]) // step
        if view.base_total == 0 and not view.open_orders and k in (0, 10):
            return [{"side": "BUY", "type": "MARKET", "quantity": "0.1"}]
        if view.base_total > 0 and not view.open_orders:
            return [
                {
                    "oco": {
                        "above": {
                            "side": "SELL",
                            "type": "LIMIT_MAKER",
                            "quantity": str(view.base_free),
                            "price": "61000",
                        },
                        "below": {
                            "side": "SELL",
                            "type": "STOP_LOSS",
                            "quantity": str(view.base_free),
                            "stop_price": "59000",
                        },
                    }
                }
            ]
        return []

    return decide


class RecordingSession:
    def __init__(self, decide: Decide) -> None:
        self._decide = decide
        self.params: Mapping[str, object] = {}
        self.warmup = 0
        self.candles: list[Candle] = []
        self.views: list[PortfolioView] = []

    async def step(
        self, candle: Candle, view: PortfolioView
    ) -> tuple[list[dict[str, Any]], list[str]]:
        self.candles.append(candle)
        self.views.append(view)
        return list(self._decide(candle, view)), []

    async def close(self) -> None:
        return None


class RecordingSandbox:
    def __init__(self, step: int) -> None:
        self._step = step
        self.sessions: list[RecordingSession] = []

    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: SymbolInfo,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> SandboxSession:
        session = RecordingSession(decide_for(self._step))
        self.sessions.append(session)
        return session


class Rig:
    def __init__(self, hours: list[Candle], minutes: list[Candle]) -> None:
        self.source = ZeroFeeSource({"BTCUSDT": BTCUSDT}, NOW)
        self.source.add("BTCUSDT", "1h", hours)
        if minutes:
            self.source.add("BTCUSDT", "1m", minutes)
        self.market = MarketDataService(
            self.source, MemoryCandleStore(), MemorySymbolStore(), clock=FakeClock(NOW)
        )
        self.sandbox = RecordingSandbox(HOUR)
        self.runs = RunBacktest(self.market, self.sandbox, RunRegistry(), FakeClock(NOW).__call__)

    async def run(self, timeframe: str = "1h", **overrides: object) -> Any:
        step = TIMEFRAME_MS[timeframe]
        self.sandbox = RecordingSandbox(step)
        self.runs = RunBacktest(self.market, self.sandbox, RunRegistry(), FakeClock(NOW).__call__)
        base: dict[str, object] = {
            "code": "builtin:oco_story",
            "symbol": "BTCUSDT",
            "timeframe": timeframe,
            "start": START,
            "end": END,
            "slippage_bps": D("0"),
        }
        base.update(overrides)
        record = await self.runs.execute(BacktestRequest(**base))  # type: ignore[arg-type]
        assert record.status is RunStatus.DONE, record.error
        return record


def fills_of(record: Any) -> list[tuple[str, str, bool]]:
    return [(str(f.side), str(f.price), f.is_maker) for f in record.fills]


def cash(record: Any) -> D:
    """Equity at the last candle; both runs end with no position, so this is the cash."""
    return D(str(record.equity_curve[-1].equity))


async def test_ac1_target_first_with_magnifier_then_stop_without_it() -> None:
    # Ambiguous hours 2 and 12. Magnifier on: hour 2 target first (+100), hour 12 stop first (-100).
    hours = hour_bars({2, 12})
    minutes = minute_bars({2, 12}, {2: "target", 12: "stop"})
    on = await Rig(hours, minutes).run(bar_magnifier=True)
    prices = [(p, m) for _, p, m in fills_of(on) if p in ("61000", "59000")]
    assert ("61000", True) in prices  # the target, as maker, at its price
    assert on.metrics.ambiguous_candles == 2
    assert on.metrics.magnifier_resolved == 2
    assert on.metrics.magnifier_missing == 0
    assert on.metrics.magnifier_still_ambiguous == 0
    # cash: 10000 + 100 (target at hour 2); the next cycle buys from 10100 and stops: 10000
    assert cash(on) == D("10000")
    off = await Rig(hours, []).run(bar_magnifier=False)
    assert cash(off) == D("9800")  # stop, stop: 10000 - 100 - 100
    assert off.metrics.magnifier_resolved == 0
    assert any("bar magnifier off: 2 ambiguous" in n.message for n in off.notices)


async def test_ac3_a_1m_run_gets_a_note_and_no_change() -> None:
    # 1m candles; the OCO is ambiguous at the 1m candles at offsets 2 and 12 from the start.
    start = T0 + WARM * MIN
    end = start + 60 * MIN
    minutes = []
    for i in range(WARM + 60):
        k = i - WARM
        if k in (2, 12):
            minutes.append(Candle(T0 + i * MIN, 60000.0, 62000.0, 58000.0, 60500.0, 10.0))
        else:
            minutes.append(Candle(T0 + i * MIN, *FLAT, 10.0))

    async def run(on: bool) -> Any:
        return await Rig([], minutes).run("1m", bar_magnifier=on, start=start, end=end)

    on = await run(True)
    off = await run(False)
    assert fills_of(on) == fills_of(off)
    assert on.metrics is not None and off.metrics is not None
    assert on.metrics.to_dict() == off.metrics.to_dict()
    assert on.metrics.ambiguous_candles == 2
    assert any(n.code == "magnifier_unavailable" for n in on.notices)
    assert not any(n.code == "magnifier_unavailable" for n in off.notices)


async def test_ac4_only_ambiguous_candles_fetch_1m_and_a_run_without_them_fetches_nothing() -> None:
    rig = Rig(hour_bars({2, 12}), minute_bars({2, 12}, {2: "stop", 12: "stop"}))
    record = await rig.run(bar_magnifier=True)
    minute_calls = [c for c in rig.source.fetch_calls if c[1] == "1m"]
    # two contiguous blocks of one ambiguous hour each: one ranged fetch per block
    assert minute_calls == [
        ("BTCUSDT", "1m", START + 2 * HOUR, START + 3 * HOUR),
        ("BTCUSDT", "1m", START + 12 * HOUR, START + 13 * HOUR),
    ]
    assert record.metrics is not None and record.metrics.ambiguous_candles == 2

    quiet_rig = Rig(hour_bars(set()), [])
    quiet_on = await quiet_rig.run(bar_magnifier=True)
    quiet_off = await Rig(hour_bars(set()), []).run(bar_magnifier=False)
    assert not [c for c in quiet_rig.source.fetch_calls if c[1] == "1m"]
    assert fills_of(quiet_on) == fills_of(quiet_off)
    assert quiet_on.metrics is not None and quiet_off.metrics is not None
    assert quiet_on.metrics.to_dict() == quiet_off.metrics.to_dict()


async def test_ac3_missing_small_candles_fall_back_and_count_once() -> None:
    # hour 2 has its minutes; hour 12 has none (missing): the worse outcome at 12, counted once.
    rig = Rig(hour_bars({2, 12}), minute_bars({2, 12}, {2: "target"}))
    record = await rig.run(bar_magnifier=True)
    assert record.metrics is not None
    assert record.metrics.magnifier_missing == 1
    assert record.metrics.magnifier_resolved == 1
    assert any(
        "1 without them" in n.message for n in record.notices if n.code == "ambiguous_candles"
    )
    # hour 2 target (+100), hour 12 stop at the worse outcome (-100): cash back to 10000
    assert cash(record) == D("10000")


async def test_ac5_strategy_sees_the_same_candles_and_views_when_the_stop_fills_either_way() -> (
    None
):
    hours = hour_bars({2, 12})
    minutes = minute_bars({2, 12}, {2: "stop", 12: "stop"})
    rig_on = Rig(hours, minutes)
    await rig_on.run(bar_magnifier=True)
    rig_off = Rig(hours, [])
    await rig_off.run(bar_magnifier=False)
    on_session, off_session = rig_on.sandbox.sessions[-1], rig_off.sandbox.sessions[-1]
    assert on_session.candles == off_session.candles
    assert all(c.t % HOUR == 0 for c in on_session.candles)  # never a 1m candle
    assert on_session.views == off_session.views


async def test_ac5_target_first_changes_only_the_fill_the_strategy_sees() -> None:
    hours = hour_bars({2})
    minutes = minute_bars({2}, {2: "target"})
    rig_on = Rig(hours, minutes)
    await rig_on.run(bar_magnifier=True)
    rig_off = Rig(hours, [])
    await rig_off.run(bar_magnifier=False)
    on_s, off_s = rig_on.sandbox.sessions[-1], rig_off.sandbox.sessions[-1]
    assert on_s.candles == off_s.candles
    assert all(c.t % HOUR == 0 for c in on_s.candles)
    # the views agree until the candle after the ambiguous one; then the target's fill shows
    cut = next(i for i, c in enumerate(on_s.candles) if c.t == START + 2 * HOUR)
    assert on_s.views[:cut] == off_s.views[:cut]
    # the target's fill is inside the ambiguous candle, so its view already shows it
    # cash 4000 after the buy; the target gives 4000 + 6100 = 10100, the stop 4000 + 5900 = 9900
    assert on_s.views[cut].quote_free == D("10100")
    assert off_s.views[cut].quote_free == D("9900")


def test_ac5_the_setting_is_part_of_the_attempt_identity() -> None:
    base = BacktestRequest(
        code="x", symbol="BTCUSDT", timeframe="1h", start=0, end=1, slippage_bps=D("0")
    )
    assert attempt_key(base) == attempt_key(replace(base, bar_magnifier=False))
    assert attempt_key(base) != attempt_key(replace(base, bar_magnifier=True))
