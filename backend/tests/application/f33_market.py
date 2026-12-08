"""F33 scenario market, shared by the local-LLM scenario and its offline check.

A scripted one-minute series. Its first 50 days are a range of +-1.5% around 100 with a period
of 144 minutes and no drift (history only: the mean reverter is backtested on it). The 10 days
before the first wake are phase 1: an uptrend of +1% per 4 h with a noise wave of +-0.4% and a
3-hour period (the trend follower is backtested on these days, all before the first wake). Phase
2 starts two wakes in: the same range, with no drift. Candle times are aligned to UTC days, so the
4 h, 1 h and 1 d candles the briefing reads close on the same grid the app uses.

The session wakes on its own 4 h candle closes (wake timeframe 4 h). Each minute the scenario
moves the fake clock and polls the app; the candles reach the briefing (Trading.candles and
Trading.tickers) and the child runs (LiveControl's candle source) the same way: only candles
closed by the fake clock are visible.

The two strategies are real indicator code (an EMA cross and a Bollinger mean reverter) run by
the sandbox on the candles, warmed up with the candles before the child's start. Each is
backtested offline on its own phase with the same code and a fill-at-close simulation; the
results are the registry rows the supervisor qualifies against.
"""

import itertools
import json
import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from application.f33_support import (
    MEAN,
    TREND,
    Supervised,
    build_supervised,
    code_of,
    supervise_request,
)
from application.paper_support import book_event
from application.test_f16_live import ScriptSandbox, ScriptSession
from papertrading.application.agents import AllowRequest
from papertrading.application.ports import DecisionRecord, Ticker
from papertrading.domain.agent.limits import ParamRange
from papertrading.domain.models import Candle

D = Decimal
MIN_MS = 60_000
HOUR_MS = 3_600_000
DAY_MS = 86_400_000
FOUR_H_MS = 4 * HOUR_MS
PRE_DAYS = 50  # flat history before the uptrend
UP_DAYS = 10  # the uptrend before the first wake
PER_DAY = 1440
UPTREND_START = PRE_DAYS * PER_DAY
W0 = (PRE_DAYS + UP_DAYS) * PER_DAY  # the first wake, in candles from the start of the history
WAKE_CANDLES = 240  # 4 h
WAKES = 12  # 2 in phase 1, 10 in phase 2 (the range shows in the 24h change after a day)
WAKE_INDEXES = [
    W0 + (k + 1) * WAKE_CANDLES for k in range(WAKES)
]  # the first 4 h close after the start
REGIME = W0 + 2 * WAKE_CANDLES  # phase 2 starts after wake 2
END = WAKE_INDEXES[-1] + 1
UP_PER_CANDLE = math.log(1.01) / WAKE_CANDLES
RANGE_PERIOD = 1440  # one cycle a day: a day of range returns to its level (24h change ~0)
RANGE_AMPLITUDE = 0.02
TIMEFRAMES_MS = {"1m": MIN_MS, "5m": 5 * MIN_MS, "15m": 15 * MIN_MS, "1h": HOUR_MS}
TIMEFRAMES_MS["4h"] = FOUR_H_MS
TIMEFRAMES_MS["1d"] = DAY_MS
TOTAL = END + 2
# The first candle is 50 + 10 days before the first wake, and the wake falls on a UTC day.
_FIRST_DAY = (1_700_000_000_000 // DAY_MS + 1) * DAY_MS
T0 = _FIRST_DAY - (PRE_DAYS + UP_DAYS) * DAY_MS
START_QUOTE = D(300)
MIN_RUN_HOURS = 4
MAX_STARTS = 4
MAX_CHILDREN = 2


DOWN_PER_CANDLE = math.log(0.98) / 240  # phase 2: -2% per 4 h


def price(index: int) -> float:
    if index < UPTREND_START:  # history before the uptrend: the same range, no drift
        return 100.0 * (1.0 + RANGE_AMPLITUDE * math.sin(2 * math.pi * index / RANGE_PERIOD))
    if index < REGIME:
        level = 100.0 * math.exp(UP_PER_CANDLE * (index - UPTREND_START))
        noise = 0.004 * math.sin(2 * math.pi * index / 180) + 0.002 * math.sin(index * 0.9)
        return level * (1.0 + noise)
    # Phase 2: a clear downtrend, -2% per 4 h with the same small noise. A long trend follower
    # loses here, so stopping it (or switching) is the right supervisor action; holding is not.
    anchor = 100.0 * math.exp(UP_PER_CANDLE * (REGIME - 1 - UPTREND_START))
    level = anchor * math.exp(DOWN_PER_CANDLE * (index - REGIME))
    noise = 0.004 * math.sin(2 * math.pi * index / 180) + 0.002 * math.sin(index * 0.9)
    return level * (1.0 + noise)


def _series() -> list[Candle]:
    out: list[Candle] = []
    prev = price(0)
    for i in range(TOTAL):
        close = price(i)
        out.append(
            Candle(
                t=T0 + i * MIN_MS,
                o=prev,
                h=max(prev, close) + 0.01,
                l=min(prev, close) - 0.01,
                c=close,
                v=1.0,
            )
        )
        prev = close
    return out


SERIES = _series()


def closed_at(index: int) -> int:
    """The fake clock time at which the one-minute candle `index` has closed and is polled."""
    return T0 + (index + 1) * MIN_MS + 2_000


def aggregate(candles: Sequence[Candle], timeframe: str, now: int | None = None) -> list[Candle]:
    """Groups of one-minute candles at a timeframe, aligned to the epoch. With `now`, only the
    groups closed by then."""
    step = TIMEFRAMES_MS[timeframe]
    groups: dict[int, list[Candle]] = {}
    for c in candles:
        groups.setdefault(c.t // step * step, []).append(c)
    out: list[Candle] = []
    for t in sorted(groups):
        if now is not None and t + step > now:
            continue
        items = groups[t]
        out.append(
            Candle(
                t=t,
                o=items[0].o,
                h=max(c.h for c in items),
                l=min(c.l for c in items),
                c=items[-1].c,
                v=sum(c.v for c in items),
            )
        )
    return out


class ScriptedMarket:
    """The candle source for the briefing (candles, tickers) and the child runs (fetch_candles)."""

    def __init__(self, series: list[Candle]) -> None:
        self._series = series
        self.now = 0

    def _index_range(self, start: int, end: int) -> tuple[int, int]:
        lo = max(0, -((T0 - start) // MIN_MS))  # first index with t >= start
        hi = min(len(self._series), max(0, -((T0 - end) // MIN_MS)))  # first index with t >= end
        return lo, hi

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        lo, hi = self._index_range(start, end)
        hi = min(hi, self._count())  # never a candle the fake clock has not closed
        inside = self._series[lo:hi]
        if timeframe == "1m":
            return inside
        return aggregate(inside, timeframe, end)

    def _count(self) -> int:
        """How many one-minute candles the fake clock has closed."""
        return max(0, min(len(self._series), (self.now - T0) // MIN_MS))

    def _visible(self) -> list[Candle]:
        return self._series[: self._count()]

    async def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        return aggregate(self._visible(), timeframe, self.now)[-limit:]

    async def tickers(self, symbols: Sequence[str], max_age_ms: int) -> dict[str, Ticker]:
        """The last close and the 24 h change of the closed candles, for each symbol."""
        visible = self._visible()
        if not visible:
            return {}
        last = visible[-1].c
        day_ago = visible[-1441].c if len(visible) > 1441 else visible[0].c
        change = Decimal(str(round((last / day_ago - 1) * 100, 4)))
        return {
            symbol: Ticker(
                symbol=symbol,
                last=Decimal(str(last)),
                change_pct=change,
                high=None,
                low=None,
                quote_volume=None,
            )
            for symbol in symbols
        }


class Trend:
    """EMA cross: buy the whole quote when the fast EMA is above the slow one, sell when below."""

    def __init__(self, params: Mapping[str, object]) -> None:
        self.fast_n = int(str(params.get("fast", 12)))
        self.slow_n = int(str(params.get("slow", 36)))
        self.fast: float | None = None
        self.slow: float | None = None

    def update(self, close: float) -> None:
        for name, n in (("fast", self.fast_n), ("slow", self.slow_n)):
            alpha = 2.0 / (n + 1)
            prev = getattr(self, name)
            setattr(self, name, close if prev is None else prev + alpha * (close - prev))

    def prime(self, warmup: Sequence[Candle]) -> None:
        for c in warmup:
            self.update(c.c)

    def __call__(self, candle: Candle, view: Any) -> list[dict[str, object]]:
        self.update(candle.c)
        if self.fast is None or self.slow is None:
            return []
        if self.fast > self.slow and view.base_free == 0 and view.quote_free > 1:
            return [_buy(view.quote_free)]
        if self.fast < self.slow and view.base_free > 0:
            return [_sell(view.base_free)]
        return []


class Revert:
    """Bollinger mean reverter: buy below the lower band (the mean less k standard deviations of
    the last `period` closes), sell back above the mean. The window spans the range's cycle."""

    def __init__(self, params: Mapping[str, object]) -> None:
        self.period = int(str(params.get("period", 20)))
        self.k = float(str(params.get("k", 1.0)))
        self.closes: list[float] = []

    def update(self, close: float) -> None:
        self.closes.append(close)
        del self.closes[: -self.period]

    def prime(self, warmup: Sequence[Candle]) -> None:
        for c in warmup:
            self.update(c.c)

    def __call__(self, candle: Candle, view: Any) -> list[dict[str, object]]:
        self.update(candle.c)
        if len(self.closes) < self.period:
            return []
        mid = statistics.fmean(self.closes)
        sd = statistics.pstdev(self.closes)
        if candle.c < mid - self.k * sd and view.base_free == 0 and view.quote_free > 1:
            return [_buy(view.quote_free)]
        if candle.c > mid and view.base_free > 0:
            return [_sell(view.base_free)]
        return []


def _buy(quote: Decimal) -> dict[str, object]:
    return {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quote_order_qty": str(quote)}


def _sell(base: Any) -> dict[str, object]:
    return {"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": str(base)}


FACTORIES: dict[str, Any] = {code_of(TREND, 2): Trend, code_of(MEAN, 1): Revert}


class StrategySandbox(ScriptSandbox):
    """Runs the real strategy for the code it is given, primed with the warmup candles."""

    def __init__(self) -> None:
        super().__init__(lambda c, v: [])

    async def open(  # type: ignore[override]
        self,
        code: str,
        params: Mapping[str, object],
        symbol: object,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> ScriptSession:
        strategy = FACTORIES[code](params)
        strategy.prime(warmup)
        return ScriptSession(strategy, self)


@dataclass
class Backtest:
    ret_pct: float
    drawdown_pct: float
    round_trips: int  # sells that closed a position
    fills: int  # every buy and sell
    sharpe: float  # of the daily equity, annualised over 365 days; 0 when it never moves


def _sharpe(daily: Sequence[float]) -> float:
    returns = [b / a - 1 for a, b in itertools.pairwise(daily) if a > 0]
    if len(returns) < 2:
        return 0.0
    spread = statistics.stdev(returns)
    return 0.0 if spread == 0 else statistics.fmean(returns) / spread * math.sqrt(365)


FEE = Decimal("0.001")  # Binance spot taker fee


def backtest(
    factory: Any, series: Sequence[Candle], params: Mapping[str, object], per_day: int = 24
) -> Backtest:
    """A plain simulation of the same strategy code: fills at the close with the 0.1% spot fee on
    every fill. Equity is sampled at each UTC day's last candle for the Sharpe ratio."""
    strategy = factory(params)
    cash = Decimal(1000)
    base = Decimal(0)
    peak = Decimal(1000)
    worst = Decimal(0)
    trips = 0
    fills = 0
    daily: list[float] = [1000.0]
    for n, candle in enumerate(series, start=1):
        price_d = Decimal(str(candle.c))
        view = SimpleNamespace(quote_free=cash, base_free=base)
        for order in strategy(candle, view):
            fills += 1
            if order["side"] == "BUY":
                quote = Decimal(str(order["quote_order_qty"]))
                base += quote * (1 - FEE) / price_d
                cash -= quote
            else:
                cash += base * price_d * (1 - FEE)
                base = Decimal(0)
                trips += 1
        equity = cash + base * price_d
        peak = max(peak, equity)
        if peak > 0:
            worst = max(worst, (peak - equity) / peak * 100)
        if n % per_day == 0 or n == len(series):
            daily.append(float(equity))
    final = cash + base * Decimal(str(series[-1].c))
    if base > 0:
        trips += 1  # a position still open at the end counts as a trade, marked at the last close
    return Backtest(float((final / 1000 - 1) * 100), float(worst), trips, fills, _sharpe(daily))


TREND_RANGES = {"fast": ParamRange(low=D(5), high=D(20)), "slow": ParamRange(low=D(25), high=D(60))}
MEAN_RANGES = {
    "period": ParamRange(low=D(10), high=D(50)),
    "k": ParamRange(low=D("0.5"), high=D(2)),
}


def allowed() -> list[AllowRequest]:
    return [
        AllowRequest(name=TREND, version=2, ranges=TREND_RANGES),
        AllowRequest(name=MEAN, version=1, ranges=MEAN_RANGES),
    ]


@dataclass
class Outcome:
    passed: bool
    journal: list[str] = field(default_factory=list[str])
    checks: dict[str, bool] = field(default_factory=dict[str, bool])
    briefings: dict[int, list[str]] = field(default_factory=dict[int, list[str]])
    wake_times: list[int] = field(default_factory=list[int])
    fills: int = 0
    backtests: dict[str, Backtest] = field(default_factory=dict[str, Backtest])
    # (label, params as the child received them, fills) for each child run
    children: list[tuple[str, dict[str, object], int]] = field(
        default_factory=list[tuple[str, dict[str, object], int]]
    )


async def run_scenario(root: Path, model: Any) -> Outcome:
    """One attempt: a fresh app over the scripted market, six 4 h wakes, then a stop with close."""
    market = ScriptedMarket(SERIES)
    # Both backtests see only history before the first wake (W0): the mean reverter the range
    # days, the trend follower the uptrend days.
    # Both run on 1h candles (the children's timeframe), with the spot fee. Uptrend: trend +80%,
    # mean 0% (no entries). Range: mean about +9%, trend about -25% (whipsawed).
    trend_bt = backtest(Trend, aggregate(SERIES[UPTREND_START:W0], "1h"), {"fast": 12, "slow": 36})
    # the mean reverter on a window as long as the trend one, just before the uptrend
    mean_bt = backtest(
        Revert,
        aggregate(SERIES[2 * UPTREND_START - W0 : UPTREND_START], "1h"),
        {"period": 20, "k": 1.0},
    )
    s: Supervised = await build_supervised(
        root,
        model=model,
        market=market,
        sandbox_factory=lambda _candles: StrategySandbox(),
        initial={"USDT": D(1000)},
        now=closed_at(W0 - 1),
    )
    s.registry.add(
        TREND,
        2,
        "R-trend",
        timeframe="1h",
        ret=trend_bt.ret_pct,
        drawdown=trend_bt.drawdown_pct,
        sharpe=trend_bt.sharpe,
        round_trips=trend_bt.round_trips,
    )
    s.registry.add(
        MEAN,
        1,
        "R-mean",
        timeframe="1h",
        ret=mean_bt.ret_pct,
        drawdown=mean_bt.drawdown_pct,
        sharpe=mean_bt.sharpe,
        round_trips=mean_bt.round_trips,
    )
    out = Outcome(passed=False, backtests={"trend@2": trend_bt, "mean@1": mean_bt})
    out.journal.append(_backtest_line("trend@2 uptrend days", trend_bt))
    out.journal.append(_backtest_line("mean@1 range days", mean_bt))
    try:
        await s.paper.ensure_started()
        agent = ""
        for index in range(W0, END + 1):
            t = closed_at(index)
            s.clock.now = t
            market.now = t
            p = price(index)
            await s.paper.live.handle(
                book_event(t, [(f"{p + 0.01:.2f}", "1000")], [(f"{p - 0.01:.2f}", "1000")])
            )
            if index == W0:
                agent = (
                    await s.agents.start(
                        supervise_request(
                            quote=str(START_QUOTE),
                            driver="builtin",
                            allowed=allowed(),
                            min_run_hours=MIN_RUN_HOURS,
                            max_starts_per_day=MAX_STARTS,
                            max_children=MAX_CHILDREN,
                        )
                    )
                ).record.config.agent_id
            await s.agents.poll_all()
            await s.live.poll_all()
            await s.settle()
        verdict = await _judge(s, agent, out)
        run_ids = [c.record.config.run_id for c in await s.live.children(agent)]
        await s.agents.stop(agent, close=True)
        out.checks["ledgers_net_zero"] = _ledgers_zero(s, agent, run_ids)
        out.passed = all(verdict.values()) and out.checks["ledgers_net_zero"]
        out.checks.update(verdict)
        out.journal.append(f"checks: {out.checks} -> {'PASS' if out.passed else 'FAIL'}")
    finally:
        await s.close()
    return out


def _ledgers_zero(s: Supervised, agent: str, run_ids: Sequence[str]) -> bool:
    keys = [f"agent:{agent}", *(f"live:{run}" for run in run_ids)]
    nets_zero = all(s.ledger_net(key, asset) == D(0) for key in keys for asset in ("USDT", "BTC"))
    return nets_zero and s.spot("BTC") == D(0)


async def _judge(s: Supervised, agent: str, out: Outcome) -> dict[str, bool]:
    # Wakes at the same candle keep the order they were decided in: a child stop wakes the
    # session again at once (AgentRun.child_changed), so a switch can share its time with a hold.
    rows = sorted(s.store.decisions(agent, 500, 0), key=lambda r: (r.time, r.decision_id))
    children = await s.live.children(agent)
    regime_time = closed_at(REGIME - 1)
    # Wake 2 is still phase 1: the regime starts after it, so a start at wake 2 counts.
    phase1_end = closed_at(REGIME)
    out.wake_times = [r.time for r in rows]
    for n, row in enumerate(rows, start=1):  # one journaled row per wake, in order
        out.briefings[n] = (row.briefing_text or "").splitlines()
        out.journal.extend(_wake_lines(n, row))
    # The range is visible in the briefing a day into phase 2 (the 24h change flattens; the 4h
    # trend word lags for days). A switch from the regime change up to 3 wakes after it shows
    # passes; earlier is fine, holding while the briefing still reads as an uptrend is right.
    # The downtrend is plain in the briefing from 8 h in (two red 4 h closes, 24h change falling).
    visible = [r.time for r in rows if r.time >= regime_time + 8 * 3_600_000]
    window_end = visible[2] if len(visible) >= 3 else (visible[-1] if visible else regime_time)
    starts_p1 = any(c.record.config.created <= phase1_end for c in children)
    switched = any(
        c.record.config.label == MEAN_LABEL and regime_time <= c.record.config.created <= window_end
        for c in children
    ) or any(
        c.record.config.label == TREND_LABEL
        and c.record.state.ended is not None
        and regime_time < c.record.state.ended <= window_end
        for c in children
    )
    limits_ok = len(children) <= MAX_STARTS and all(
        c.record.config.label in (TREND_LABEL, MEAN_LABEL) for c in children
    )
    fills = [_fills(s, c.record.config.run_id) for c in children]
    out.fills = sum(fills)
    out.children = [
        (c.record.config.label, dict(c.record.config.params), n)
        for c, n in zip(children, fills, strict=True)
    ]
    return {"started_in_phase1": starts_p1, "switched_or_stopped": switched, "limits_ok": limits_ok}


TREND_LABEL = TREND + "@2"
MEAN_LABEL = MEAN + "@1"
BRIEF_LINES = ("BTCUSDT last", "Trend", "Last 12")


def _fills(s: Supervised, run_id: str) -> int:
    rows = s.paper.ledger(f"live:{run_id}", 100_000, 0)
    return sum(1 for r in rows if r.asset == "BTC" and r.free_delta != 0)


def _backtest_line(label: str, bt: Backtest) -> str:
    return (
        f"backtest {label}: return {bt.ret_pct:.2f}%, drawdown {bt.drawdown_pct:.2f}%, "
        f"sharpe {bt.sharpe:.2f}, round trips {bt.round_trips}, fills {bt.fills}"
    )


def _wake_lines(n: int, row: DecisionRecord) -> list[str]:
    """One wake for the journal: its decision, every tool call with its arguments and result
    code (anything but ok is a refusal or a failure), and the briefing lines the model reads
    for the market."""
    lines = [f"wake {n} {row.time} {row.action}: {row.reasoning[:160]}"]
    if row.tool_calls:
        try:
            calls: list[Any] = json.loads(row.tool_calls)
        except ValueError:
            lines.append("  tool calls: not readable (the journal keeps 2000 characters)")
            calls = []
        for call in calls:
            result = str(call.get("result", ""))
            tag = "" if result == "ok" else "  REFUSED"
            lines.append(f"  tool {call.get('name')}({call.get('arguments', '')}) -> {result}{tag}")
    for line in (row.briefing_text or "").splitlines():
        if line.strip().startswith(BRIEF_LINES):
            lines.append(f"  briefing: {line.strip()}")
    return lines
