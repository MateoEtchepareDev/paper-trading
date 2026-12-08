"""F23 tester: the magnifier's resolution rules, pass 2, determinism, attempts and fetch economy.

Hand-computed numbers. Fees are zero and slippage is zero, so a fill is at its trigger price and a
round trip of 0.1 BTC changes cash by price times 0.1. The quote balance starts at 10000 USDT.

Hourly candles are flat at 60000 (open = high = low = close). The simulated hours are k = 0..59
from START. An ambiguous hour has high 62000 and low 58000 (the target 61000 and the stop 59000
are both reached), open 60000 and close 60000.

Long cycle (Script "long"): at k=0 the strategy buys 0.1 BTC at market, filled at k=1 open 60000
(cash 10000 -> 4000). At k=1 it places an OCO sell: target 61000 (LIMIT_MAKER) and stop 59000
(STOP_LOSS). The OCO is live from k=2, so hour 2 is the first ambiguous candle:
  target 61000 fills: cash 4000 + 6100 = 10100
  stop 59000 fills:   cash 4000 + 5900 = 9900
  stop at a gap open 58500: cash 4000 + 5850 = 9850
Equity at the end equals cash, because the position is closed.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from domain.fixtures import BTCUSDT

from application.f22_support import CODE as F22_CODE
from application.f22_support import build_rig
from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.application.guard import GuardService
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS, SandboxSession
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRecord, RunRegistry, RunStatus
from papertrading.application.sweeps import SweepRequest
from papertrading.domain.engine.magnifier import (
    complete_blocks,
    contiguous_blocks,
    smaller_timeframe,
)
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle, Side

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
FLAT = 60000.0
Decide = Callable[[Candle, PortfolioView], list[dict[str, Any]]]
Make = Callable[[], Decide]

# (open, high, low, close) of the first minutes of an ambiguous hour; the rest are flat at 60000.
MINUTE_SHAPES: dict[str, list[tuple[float, float, float, float]]] = {
    # minute 0 reaches neither exit; minute 1 reaches 61200, so the target (61000) fires first
    "target_first": [(60000, 60500, 59800, 60000), (60000, 61200, 60000, 61000)],
    # minute 0 low 58500 triggers the stop at its trigger price 59000 (open 60000 is above it)
    "stop_first": [(60000, 60200, 58500, 59500)],
    # one minute reaches both exits: still ambiguous
    "both": [(60000, 62000, 58000, 60000)],
    # the minute opens at 58500, through the stop: the gap rule fills at the open
    "gap": [(58500, 58600, 58400, 58450)],
    # buy-side OCO: the minute's low 58500 reaches the buy limit 59000, the high 60200 not the stop
    "limit_first_buy": [(60000, 60200, 58500, 60000)],
    # buy-side OCO: the minute's high 61500 reaches the buy stop 61000 first
    "stop_first_buy": [(60000, 61500, 60000, 61000)],
}


class ZeroFeeSource(FakeSource):
    async def fetch_fees(self) -> dict[str, FeeSchedule]:
        return {symbol: FeeSchedule(maker=D("0"), taker=D("0")) for symbol in self.symbols_info}


def hour_bars(ambiguous: set[int]) -> list[Candle]:
    """Hourly candles over the warm-up and the simulated hours. Offsets count from START."""
    out: list[Candle] = []
    for i in range(WARM + SIM):
        k = i - WARM
        t = T0 + i * HOUR
        if k in ambiguous:
            out.append(Candle(t, FLAT, 62000.0, 58000.0, FLAT, 10.0))
        else:
            out.append(Candle(t, FLAT, FLAT, FLAT, FLAT, 10.0))
    return out


def minute_bars(modes: Mapping[int, str], drop: Sequence[int] = ()) -> list[Candle]:
    """The 60 one-minute candles of each listed hour, shaped by its mode. `drop` removes the
    minutes at those indexes of the first listed hour (a gap in the smaller candles)."""
    out: list[Candle] = []
    for k in sorted(modes):
        shaped = MINUTE_SHAPES[modes[k]]
        hour_start = START + k * HOUR
        for m in range(60):
            if k == min(modes) and m in drop:
                continue
            o, h, low, c = shaped[m] if m < len(shaped) else (FLAT, FLAT, FLAT, FLAT)
            out.append(Candle(hour_start + m * MIN, o, h, low, c, 5.0))
    return out


def stop_limit_leg(price: str) -> dict[str, Any]:
    return {
        "side": "SELL",
        "type": "STOP_LOSS_LIMIT",
        "quantity": "0.1",
        "stop_price": "59000",
        "price": price,
        "time_in_force": "GTC",
    }


class Script:
    """A one-position strategy, fresh for every pass (every session gets its own instance).

    side "long": buy 0.1 at market, then an OCO sell (target 61000, stop 59000, or a stop-limit
    leg priced `stop_limit` when given). With `reenter`, a target exit buys again once.
    side "buy": a buy-side OCO at the first candle (limit 59000 below, stop 61000 above).
    """

    def __init__(
        self, side: str = "long", reenter: str | None = None, stop_limit: str | None = None
    ) -> None:
        self._side = side
        self._reenter = reenter  # None, "target" (after a target exit) or "any" (after any exit)
        self._stop_limit = stop_limit
        self._stage = "entry"
        self._reentered = False

    def __call__(self, candle: Candle, view: PortfolioView) -> list[dict[str, Any]]:
        if self._side == "buy":
            return self._buy_oco()
        if self._stage == "entry":
            self._stage = "protect"
            return [{"side": "BUY", "type": "MARKET", "quantity": "0.1"}]
        if self._stage == "protect" and view.base_total > 0 and not view.open_orders:
            self._stage = "watch"
            return [self._sell_oco(str(view.base_free))]
        if self._stage == "watch" and view.base_total == 0 and not view.open_orders:
            return self._after_exit(view)
        return []

    def _buy_oco(self) -> list[dict[str, Any]]:
        if self._stage != "entry":
            return []
        self._stage = "watch"
        leg_below = {"side": "BUY", "type": "LIMIT_MAKER", "quantity": "0.1", "price": "59000"}
        leg_above = {"side": "BUY", "type": "STOP_LOSS", "quantity": "0.1", "stop_price": "61000"}
        return [{"oco": {"above": leg_above, "below": leg_below}}]

    def _sell_oco(self, quantity: str) -> dict[str, Any]:
        above = {"side": "SELL", "type": "LIMIT_MAKER", "quantity": quantity, "price": "61000"}
        below: dict[str, Any] = {
            "side": "SELL",
            "type": "STOP_LOSS",
            "quantity": quantity,
            "stop_price": "59000",
        }
        if self._stop_limit is not None:
            below = stop_limit_leg(self._stop_limit)
        return {"oco": {"above": above, "below": below}}

    def _after_exit(self, view: PortfolioView) -> list[dict[str, Any]]:
        sells = [f for f in view.new_fills if f.side is Side.SELL]
        wanted = self._reenter == "any" or (
            self._reenter == "target" and bool(sells) and sells[-1].price == D("61000")
        )
        if wanted and not self._reentered and sells:
            self._reentered = True
            self._stage = "protect"
            return [{"side": "BUY", "type": "MARKET", "quantity": "0.1"}]
        self._stage = "done"
        return []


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
    def __init__(self, make: Make) -> None:
        self._make = make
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
        session = RecordingSession(self._make())
        self.sessions.append(session)
        return session


class Rig:
    """One market (with its candle cache) over the given candles; each run gets a fresh engine
    and sandbox, so the fetch counts show what the cache already held."""

    def __init__(self, hours: list[Candle], minutes: list[Candle]) -> None:
        self.source = ZeroFeeSource({"BTCUSDT": BTCUSDT}, NOW)
        self.source.add("BTCUSDT", "1h", hours)
        if minutes:
            self.source.add("BTCUSDT", "1m", minutes)
        self.market = MarketDataService(
            self.source, MemoryCandleStore(), MemorySymbolStore(), clock=FakeClock(NOW)
        )
        self.sessions: list[RecordingSession] = []

    def minute_fetches(self) -> list[tuple[str, str, int, int]]:
        return [call for call in self.source.fetch_calls if call[1] == "1m"]

    async def run(
        self, make: Make | None = None, *, guard: GuardService | None = None, **overrides: object
    ) -> RunRecord:
        sandbox = RecordingSandbox(make or Script)
        engine = RunBacktest(self.market, sandbox, RunRegistry(), FakeClock(NOW).__call__, guard)
        base: dict[str, object] = {
            "code": "# f23 tester strategy",
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "start": START,
            "end": END,
            "slippage_bps": D("0"),
        }
        base.update(overrides)
        record = await engine.execute(BacktestRequest(**base))  # type: ignore[arg-type]
        assert record.status is RunStatus.DONE, record.error
        self.sessions = sandbox.sessions
        return record


def fills_of(record: RunRecord) -> list[tuple[str, Decimal, bool]]:
    return [(str(f.side), D(str(f.price)), f.is_maker) for f in record.fills]


def cash(record: RunRecord) -> Decimal:
    """Equity at the last candle. Every test case ends flat, except where it says otherwise."""
    return D(str(record.equity_curve[-1].equity))


def notes(record: RunRecord, code: str) -> list[str]:
    return [n.message for n in record.notices if n.code == code]


# Timeframe map and block arithmetic (domain).


@pytest.mark.parametrize(
    ("big", "small", "per_candle"),
    [("1h", "1m", 60), ("4h", "5m", 48), ("1d", "15m", 96), ("15m", "1m", 15), ("5m", "1m", 5)],
)
def test_map_gives_a_whole_number_of_small_candles_under_300(
    big: str, small: str, per_candle: int
) -> None:
    assert smaller_timeframe(big) == small
    assert TIMEFRAME_MS[big] // TIMEFRAME_MS[small] == per_candle
    assert per_candle <= 300


def test_1m_has_no_smaller_timeframe() -> None:
    assert smaller_timeframe("1m") is None


def test_complete_blocks_leaves_out_a_candle_with_any_small_candle_missing() -> None:
    minutes = minute_bars({2: "stop_first"}, drop=[30])
    assert complete_blocks(minutes, [START + 2 * HOUR], HOUR, MIN) == {}
    full = minute_bars({2: "stop_first"})
    found = complete_blocks(full, [START + 2 * HOUR], HOUR, MIN)
    assert len(found[START + 2 * HOUR]) == 60


def test_contiguous_blocks_merge_adjacent_hours_and_split_gaps() -> None:
    t = START
    assert contiguous_blocks([t, t + HOUR, t + 2 * HOUR, t + 5 * HOUR], HOUR) == [
        (t, t + 3 * HOUR),
        (t + 5 * HOUR, t + 6 * HOUR),
    ]


# Partial small candles: missing, worse outcome, counted once.


async def test_one_missing_minute_makes_the_candle_missing_and_takes_the_stop() -> None:
    # 59 of the 60 minutes of hour 2 are stored; the target would fire at minute 1, but the
    # hour is incomplete, so the worse outcome (the stop at 59000) is kept and counted missing.
    rig = Rig(hour_bars({2}), minute_bars({2: "target_first"}, drop=[30]))
    on = await rig.run(bar_magnifier=True)
    assert fills_of(on)[-1] == ("SELL", D("59000"), False)
    assert cash(on) == D("9900")
    assert on.metrics is not None
    assert (on.metrics.ambiguous_candles, on.metrics.magnifier_resolved) == (1, 0)
    assert on.metrics.magnifier_missing == 1
    assert on.metrics.magnifier_still_ambiguous == 0
    assert notes(on, "ambiguous_candles") == [
        "bar magnifier on: 1 ambiguous candle(s); 0 decided from smaller candles, "
        "1 without them (worse outcome), 0 still ambiguous (worse outcome)"
    ]


# Resolution edge cases on a long OCO.


@pytest.mark.parametrize(
    ("mode", "on_cash", "fill", "maker", "resolved", "still"),
    [
        # target minute before any stop minute: the target fills at 61000 as maker
        ("target_first", "10100", D("61000"), True, 1, 0),
        # the stop minute comes first: stop at its trigger 59000 (taker)
        ("stop_first", "9900", D("59000"), False, 1, 0),
        # both exits in one minute: still ambiguous, the worse leg (stop) fills
        ("both", "9900", D("59000"), False, 0, 1),
        # the minute gaps below the stop: the gap rule fills at the open 58500
        ("gap", "9850", D("58500"), False, 1, 0),
    ],
)
async def test_minute_resolution_of_a_long_oco(
    mode: str, on_cash: str, fill: Decimal, maker: bool, resolved: int, still: int
) -> None:
    on = await Rig(hour_bars({2}), minute_bars({2: mode})).run(bar_magnifier=True)
    assert fills_of(on)[-1] == ("SELL", fill, maker)
    assert cash(on) == D(on_cash)
    assert on.metrics is not None
    assert (on.metrics.ambiguous_candles, on.metrics.magnifier_resolved) == (1, resolved)
    assert (on.metrics.magnifier_still_ambiguous, on.metrics.magnifier_missing) == (still, 0)

    off = await Rig(hour_bars({2}), []).run(bar_magnifier=False)
    assert fills_of(off)[-1] == ("SELL", D("59000"), False)
    assert cash(off) == D("9900")
    assert off.metrics is not None and off.metrics.magnifier_resolved == 0
    assert notes(off, "ambiguous_candles") == [
        "bar magnifier off: 1 ambiguous candle(s) assumed the worse outcome"
    ]


async def test_stop_limit_leg_priced_through_the_trigger_fills_at_once() -> None:
    # Stop 59000, limit 58900: at the trigger 59000 the sell is marketable (59000 >= 58900),
    # so it fills at once at 59000, as taker, with the magnifier on or off.
    hours, minutes = hour_bars({2}), minute_bars({2: "stop_first"})
    on = await Rig(hours, minutes).run(lambda: Script(stop_limit="58900"), bar_magnifier=True)
    off = await Rig(hours, []).run(lambda: Script(stop_limit="58900"), bar_magnifier=False)
    for record in (on, off):
        assert fills_of(record)[-1] == ("SELL", D("59000"), False)
        assert cash(record) == D("9900")


async def test_stop_limit_leg_not_marketable_at_trigger_rests_and_fills_at_the_next_open() -> None:
    # Stop 59000, limit 59100: at the trigger 59000 the sell is below the limit, so the order
    # is triggered and rests as a limit. Nothing fills in hour 2, even when the minute shows
    # the stop first. At hour 3 the open 60000 is above the limit, so it fills at the open as
    # taker: cash 4000 + 6000 = 10000 (not 4000 + 5910 at the limit price).
    hours, minutes = hour_bars({2}), minute_bars({2: "stop_first"})
    on = await Rig(hours, minutes).run(lambda: Script(stop_limit="59100"), bar_magnifier=True)
    off = await Rig(hours, []).run(lambda: Script(stop_limit="59100"), bar_magnifier=False)
    for record in (on, off):
        assert fills_of(record) == [("BUY", D("60000"), False), ("SELL", D("60000"), False)]
        assert record.fills[1].time == START + 3 * HOUR
        assert cash(record) == D("10000")
    assert on.metrics is not None and on.metrics.magnifier_resolved == 1


async def test_stop_limit_leg_with_the_target_first_fills_the_target_when_magnifier_is_on() -> None:
    # The target minute comes first: the limit leg wins, the stop-limit is expired (cash 10100).
    # Off, the worse outcome is the stop-limit, which rests as above: cash 10000.
    hours, minutes = hour_bars({2}), minute_bars({2: "target_first"})
    on = await Rig(hours, minutes).run(lambda: Script(stop_limit="59100"), bar_magnifier=True)
    off = await Rig(hours, []).run(lambda: Script(stop_limit="59100"), bar_magnifier=False)
    assert fills_of(on)[-1] == ("SELL", D("61000"), True)
    assert cash(on) == D("10100")
    assert cash(off) == D("10000")


async def test_buy_side_oco_both_legs_resolve_by_minute() -> None:
    # Short-side (buy-side) OCO placed at k=0: buy limit 59000 below, buy stop 61000 above.
    # Limit minute first: the buy fills at 59000 (maker), so equity is 10000 - 5900 + 6000 = 10100.
    # Stop minute first, and the off case: the buy fills at 61000 (taker): equity 9900.
    # Equity at the end includes the 0.1 BTC held at close 60000.
    hours = hour_bars({2})
    limit_on = await Rig(hours, minute_bars({2: "limit_first_buy"})).run(
        lambda: Script("buy"), bar_magnifier=True
    )
    assert fills_of(limit_on)[-1] == ("BUY", D("59000"), True)
    assert cash(limit_on) == D("10100")  # equity: 10000 - 5900 + 0.1 BTC at 60000
    assert limit_on.metrics is not None and limit_on.metrics.magnifier_resolved == 1

    stop_on = await Rig(hours, minute_bars({2: "stop_first_buy"})).run(
        lambda: Script("buy"), bar_magnifier=True
    )
    assert fills_of(stop_on)[-1] == ("BUY", D("61000"), False)
    assert cash(stop_on) == D("9900")  # equity: 10000 - 6100 + 6000

    off = await Rig(hours, []).run(lambda: Script("buy"), bar_magnifier=False)
    assert fills_of(off)[-1] == ("BUY", D("61000"), False)
    assert cash(off) == D("9900")


# Pass 2 diverging from pass 1.


async def test_pass_two_creates_a_new_ambiguous_candle_counted_missing() -> None:
    # Pass 1 (worse outcome): the stop fills at hour 2, the strategy does not re-enter, so hour 2
    # is the only ambiguous candle. Pass 2 (magnifier): the target fills at hour 2, the strategy
    # buys again (fills at hour 3 open 60000) and protects it: hour 4 is ambiguous in pass 2 only.
    # Only hour 2 has small candles. Lead fix: a third pass fetches hour 4's (none exist), so it
    # is counted as missing and takes the stop:
    # cash 10100 - 6000 + 5900 = 10000 (the last fill is the stop at 59000).
    rig = Rig(hour_bars({2, 4}), minute_bars({2: "target_first"}))
    on = await rig.run(lambda: Script(reenter="target"), bar_magnifier=True)
    assert fills_of(on) == [
        ("BUY", D("60000"), False),
        ("SELL", D("61000"), True),
        ("BUY", D("60000"), False),
        ("SELL", D("59000"), False),
    ]
    assert cash(on) == D("10000")
    assert on.metrics is not None
    assert on.metrics.ambiguous_candles == 2
    assert on.metrics.magnifier_resolved == 1
    assert on.metrics.magnifier_missing == 1
    assert on.metrics.magnifier_still_ambiguous == 0
    assert len(rig.minute_fetches()) == 2  # hour 2 after pass 1, hour 4 after pass 2
    assert len(rig.sessions) == 3  # three passes, each with a fresh session
    assert all(s.candles == rig.sessions[0].candles for s in rig.sessions)


async def test_pass_two_ambiguity_should_be_resolved_from_stored_small_candles() -> None:
    rig = Rig(hour_bars({2, 4}), minute_bars({2: "target_first", 4: "target_first"}))
    on = await rig.run(lambda: Script(reenter="target"), bar_magnifier=True)
    assert cash(on) == D("10200")
    assert on.metrics is not None
    assert on.metrics.magnifier_resolved == 2
    assert on.metrics.magnifier_missing == 0


# Determinism, no look-ahead, and identical runs when nothing is ambiguous.


async def test_two_runs_give_the_same_fills_metrics_fingerprint_and_notes() -> None:
    rig = Rig(hour_bars({2, 4}), minute_bars({2: "target_first"}))
    first = await rig.run(lambda: Script(reenter="target"), bar_magnifier=True)
    second = await rig.run(lambda: Script(reenter="target"), bar_magnifier=True)
    assert fills_of(first) == fills_of(second)
    assert first.metrics is not None and second.metrics is not None
    assert first.metrics.to_dict() == second.metrics.to_dict()
    assert first.fingerprint == second.fingerprint
    assert [n.message for n in first.notices] == [n.message for n in second.notices]


async def test_strategy_never_receives_a_small_candle_and_gets_every_hour() -> None:
    rig = Rig(hour_bars({2}), minute_bars({2: "target_first"}))
    await rig.run(bar_magnifier=True)
    seen = rig.sessions[-1].candles
    assert len(seen) == SIM
    assert all(c.t % HOUR == 0 for c in seen)


async def test_strategy_inputs_match_with_the_magnifier_on_and_off() -> None:
    hours = hour_bars({2})
    on_rig = Rig(hours, minute_bars({2: "target_first"}))
    await on_rig.run(bar_magnifier=True)
    off_rig = Rig(hours, [])
    await off_rig.run(bar_magnifier=False)
    on_s, off_s = on_rig.sessions[-1], off_rig.sessions[-1]
    assert on_s.candles == off_s.candles
    cut = next(i for i, c in enumerate(on_s.candles) if c.t == START + 2 * HOUR)
    # before the ambiguous hour both runs show the same views
    assert on_s.views[:cut] == off_s.views[:cut]
    # the view of hour 2 already shows the fill of the chosen exit
    assert on_s.views[cut].quote_free == D("10100")
    assert off_s.views[cut].quote_free == D("9900")


async def test_no_ambiguous_candle_means_magnifier_on_equals_off() -> None:
    quiet_on_rig = Rig(hour_bars(set()), [])
    on = await quiet_on_rig.run(bar_magnifier=True)
    off = await Rig(hour_bars(set()), []).run(bar_magnifier=False)
    assert fills_of(on) == fills_of(off) == [("BUY", D("60000"), False)]
    assert cash(on) == cash(off) == D("10000")  # 4000 cash + 0.1 BTC at 60000, still open
    assert on.metrics is not None and off.metrics is not None
    assert on.metrics.to_dict() == off.metrics.to_dict()
    assert on.fingerprint == off.fingerprint
    assert [n.message for n in on.notices] == [n.message for n in off.notices]
    assert quiet_on_rig.minute_fetches() == []


# Fetch economy: one ranged fetch per contiguous block, cached afterwards.


async def test_one_ranged_fetch_per_ambiguous_block_then_none_from_the_cache() -> None:
    # Re-entry after the stop at hour 2 puts the next OCO in place, so hour 4 is ambiguous too:
    # two blocks of one hour each. Stop minutes in both: the stop fills at 59000 at hour 2
    # (cash 9900), the re-entry fills at hour 3 open 60000 (cash 3900), and the stop at hour 4
    # gives 3900 + 5900 = 9800, with or without the magnifier.
    rig = Rig(hour_bars({2, 4}), minute_bars({2: "stop_first", 4: "stop_first"}))
    first = await rig.run(lambda: Script(reenter="any"), bar_magnifier=True)
    assert rig.minute_fetches() == [
        ("BTCUSDT", "1m", START + 2 * HOUR, START + 3 * HOUR),
        ("BTCUSDT", "1m", START + 4 * HOUR, START + 5 * HOUR),
    ]
    assert first.metrics is not None and first.metrics.ambiguous_candles == 2
    assert first.metrics.magnifier_resolved == 2
    assert cash(first) == D("9800")

    before = len(rig.source.fetch_calls)
    again = await rig.run(lambda: Script(reenter="any"), bar_magnifier=True)
    assert len(rig.source.fetch_calls) == before  # the cache answered every block
    assert fills_of(again) == fills_of(first)


# Attempts: on and off are two attempts; reruns add nothing.


async def test_on_and_off_are_two_attempts_and_reruns_add_none(tmp_path: Path) -> None:
    hours = hour_bars({2})
    rig = Rig(hours, minute_bars({2: "target_first"}))
    db = Database(tmp_path / "f23-attempts.db")
    clock = FakeClock(NOW).__call__
    guard = GuardService(SqliteGuardStore(db), rig.market, clock)

    def count() -> int:
        return int(db.query("SELECT COUNT(*) AS n FROM attempts")[0]["n"])

    on = await rig.run(guard=guard, bar_magnifier=True)
    assert count() == 1 and on.metrics is not None and on.metrics.attempts == 1
    off = await rig.run(guard=guard, bar_magnifier=False)
    assert count() == 2 and off.metrics is not None and off.metrics.attempts == 2
    await rig.run(guard=guard, bar_magnifier=True)
    await rig.run(guard=guard, bar_magnifier=False)
    assert count() == 2


async def test_sweeps_pass_the_setting_to_every_run_and_count_it_as_attempts(
    tmp_path: Path,
) -> None:
    rig = build_rig(tmp_path / "f23-sweep.db")
    base = BacktestRequest(
        code=F22_CODE,
        symbol="BTCUSDT",
        timeframe="1h",
        start=START,
        end=END,
        bar_magnifier=True,
    )
    row = await rig.sweeps.start(SweepRequest(base=base, grid={"qty": [1, 2]}))
    await rig.sweeps.wait(row.sweep_id)
    assert row.settings["bar_magnifier"] is True
    for run_id in row.run_ids:
        record = await rig.registry.find(run_id)
        assert record is not None and record.request.bar_magnifier is True
    on_count = int(rig.db.query("SELECT COUNT(*) AS n FROM attempts")[0]["n"])
    assert on_count == 2

    off_row = await rig.sweeps.start(
        SweepRequest(base=replace(base, bar_magnifier=False), grid={"qty": [1, 2]})
    )
    await rig.sweeps.wait(off_row.sweep_id)
    assert off_row.settings["bar_magnifier"] is False
    assert int(rig.db.query("SELECT COUNT(*) AS n FROM attempts")[0]["n"]) == 4
