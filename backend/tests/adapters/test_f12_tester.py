"""F12 tester checks: significance numbers against an independent calculation, the holdout seen only
through the MCP tools, attempt counting, the tool schemas and the summary limits."""

import json
import math
import random
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from application.test_run_backtest import HOUR, T0, FakeSandbox, flip_flop, wave_candles
from domain.fixtures import BTCUSDT
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.formatters import backtest_summary
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.tools import BacktestTools
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.market_data import MarketDataService
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRecord, RunRegistry, RunStatus
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.guard.warnings import run_warnings
from papertrading.domain.metrics import significance as sig
from papertrading.domain.metrics.report import Metrics, MetricsInput, compute_metrics
from papertrading.domain.models import Candle

CODE = "def on_candle(ctx):\n    pass\n"
NOW1 = T0 + 700 * HOUR  # first clock: 700 candles stored, latest open time T0 + 699h
NOW2 = T0 + 900 * HOUR  # later clock: more data arrives
FROZEN = T0 + 559 * HOUR  # 699h span minus 20% = 559.2h, floored to the hour
START = T0 + 500 * HOUR
FAR_END = T0 + 5000 * HOUR
TOL = 1e-6
SEEN_TYPE = Callable[[Candle, PortfolioView], list[dict[str, object]]]


# ---------------------------------------------------------------- 1. independent statistics


def _need(value: float | None) -> float:
    assert value is not None
    return value


def _phi(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _phi_inv(p: float) -> float:
    lo, hi = -40.0, 40.0
    for _ in range(300):
        mid = (lo + hi) / 2.0
        if _phi(mid) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _ref_moments(xs: Sequence[float]) -> tuple[float, float, float, float]:
    n = len(xs)
    mu = sum(xs) / n
    c2 = sum((x - mu) ** 2 for x in xs) / n
    c3 = sum((x - mu) ** 3 for x in xs) / n
    c4 = sum((x - mu) ** 4 for x in xs) / n
    return mu, c2, c3, c4


def _ref_stats(xs: Sequence[float]) -> tuple[float, float, float, float]:
    """SR (sample sd), skew, kurtosis (not excess) and the estimate denominator."""
    n = len(xs)
    mu, c2, c3, c4 = _ref_moments(xs)
    sd = math.sqrt(sum((x - mu) ** 2 for x in xs) / (n - 1))
    sr = mu / sd
    g3 = c3 / c2**1.5
    g4 = c4 / c2**2
    den = 1.0 - g3 * sr + (g4 - 1.0) / 4.0 * sr * sr
    return sr, g3, g4, den


def _ref_psr(sr: float, sr_star: float, t: int, g3: float, g4: float) -> float:
    den = 1.0 - g3 * sr + (g4 - 1.0) / 4.0 * sr * sr
    return _phi((sr - sr_star) * math.sqrt(t - 1) / math.sqrt(den))


def _ref_dsr(xs: Sequence[float], n_attempts: int) -> float:
    sr, g3, g4, den = _ref_stats(xs)
    t = len(xs)
    if n_attempts == 1:
        sr0 = 0.0
    else:
        v = den / (t - 1)
        g = 0.5772156649015329
        sr0 = math.sqrt(v) * (
            (1 - g) * _phi_inv(1 - 1 / n_attempts) + g * _phi_inv(1 - 1 / (n_attempts * math.e))
        )
    return _ref_psr(sr, sr0, t, g3, g4)


def _series_skewed() -> list[float]:
    rng = random.Random(20260)
    return [math.exp(rng.gauss(0.0, 0.2)) - 1.0 for _ in range(250)]


def _series_fat_tailed() -> list[float]:
    rng = random.Random(7)
    out: list[float] = []
    for _ in range(300):
        shock = rng.random() < 0.03
        out.append(rng.gauss(0.0003, 0.01) + (rng.choice([-0.08, 0.08]) if shock else 0.0))
    return out


def test_skewed_series_matches_independent_moments_and_probabilities() -> None:
    xs = _series_skewed()
    sr, g3, g4, _ = _ref_stats(xs)
    assert g3 > 0.5  # really positively skewed
    assert abs(_need(sig.sharpe_per_period(xs)) - sr) < TOL
    assert abs(_need(sig.skewness(xs)) - g3) < TOL
    assert abs(_need(sig.kurtosis(xs)) - g4) < TOL
    assert (
        abs(
            _need(sig.probabilistic_sharpe(sr, 0.0, len(xs), g3, g4))
            - _ref_psr(sr, 0.0, len(xs), g3, g4)
        )
        < TOL
    )


def test_fat_tailed_series_matches_independent_moments_and_probabilities() -> None:
    xs = _series_fat_tailed()
    sr, g3, g4, _ = _ref_stats(xs)
    assert g4 > 4.0  # really fat-tailed
    assert abs(_need(sig.sharpe_per_period(xs)) - sr) < TOL
    assert abs(_need(sig.skewness(xs)) - g3) < TOL
    assert abs(_need(sig.kurtosis(xs)) - g4) < TOL
    assert (
        abs(
            _need(sig.probabilistic_sharpe(sr, 0.0, len(xs), g3, g4))
            - _ref_psr(sr, 0.0, len(xs), g3, g4)
        )
        < TOL
    )


def test_deflated_sharpe_matches_independent_value_for_1_10_100_attempts() -> None:
    for xs in (_series_skewed(), _series_fat_tailed()):
        for n in (1, 10, 100):
            got = sig.deflated_sharpe(xs, [], n)
            want = _ref_dsr(xs, n)
            assert got is not None
            assert abs(got - want) < TOL, (n, got, want)
        # N = 1 is PSR(0)
        sr, g3, g4, _ = _ref_stats(xs)
        assert abs(_need(sig.deflated_sharpe(xs, [], 1)) - _ref_psr(sr, 0.0, len(xs), g3, g4)) < TOL


def test_deflated_sharpe_goes_down_as_attempts_go_up() -> None:
    xs = _series_skewed()
    values = [sig.deflated_sharpe(xs, [], n) for n in (1, 10, 100)]
    assert values[0] > values[1] > values[2]  # type: ignore[operator]


def test_deflated_sharpe_with_attempt_sharpes_uses_their_sample_variance() -> None:
    xs = _series_skewed()
    attempts = [0.02, 0.05, 0.11, -0.03, 0.08]
    sr, g3, g4, _ = _ref_stats(xs)
    mean_a = sum(attempts) / len(attempts)
    var_a = sum((a - mean_a) ** 2 for a in attempts) / (len(attempts) - 1)
    g = 0.5772156649015329
    n = 5
    sr0 = math.sqrt(var_a) * ((1 - g) * _phi_inv(1 - 1 / n) + g * _phi_inv(1 - 1 / (n * math.e)))
    want = _ref_psr(sr, sr0, len(xs), g3, g4)
    got = sig.deflated_sharpe(xs, attempts, n)
    assert got is not None and abs(got - want) < TOL


def test_t_statistic_matches_statistics_module() -> None:
    import statistics

    pnls = [1.0 + 0.3 * math.sin(i) - (0.5 if i % 4 == 0 else 0.0) for i in range(35)]
    want = statistics.fmean(pnls) / (statistics.stdev(pnls) / math.sqrt(len(pnls)))
    got = sig.t_statistic(pnls)
    assert got is not None and abs(got - want) < TOL


def test_bootstrap_is_repeatable_and_contains_the_observed_total() -> None:
    trips = [0.01 + 0.002 * math.sin(i) for i in range(40)]
    first = sig.bootstrap_return_ci(trips)
    second = sig.bootstrap_return_ci(trips)
    assert first is not None and first == second
    low, high = first
    observed = (math.prod(1.0 + t for t in trips) - 1.0) * 100.0
    assert low < high
    assert low <= observed <= high, (low, observed, high)


def test_values_that_cannot_be_computed_are_none_not_nan() -> None:
    flat = [0.01] * 10
    assert sig.sharpe_per_period(flat) is None
    assert sig.deflated_sharpe(flat, [], 10) is None
    assert sig.t_statistic([5.0] * 10) is None
    assert sig.bootstrap_return_ci([0.01] * 4) is None


# ---------------------------------------------------------------- 2. holdout through MCP only


class Rig:
    def __init__(self, db_path: Path, holdout_pct: float, strategy: Any = None) -> None:
        self.clock = FakeClock(NOW1)
        self.seen: list[int] = []
        self.sandbox = FakeSandbox(strategy or _recorder(self.seen))
        self.source = FakeSource({"BTCUSDT": BTCUSDT}, NOW1)
        self.source.add("BTCUSDT", "1h", wave_candles(1000))
        db = Database(db_path)
        self.market = MarketDataService(
            self.source, MemoryCandleStore(), MemorySymbolStore(), clock=self.clock
        )
        self.guard = GuardService(
            SqliteGuardStore(db), self.market, self.clock, initial_holdout_pct=holdout_pct
        )
        registry = RunRegistry(store=SqliteRunStore(db))
        tools = BacktestTools(
            GetGuide("guide", {}, self.market, self.guard),
            self.market,
            ValidateStrategy(self.market, self.sandbox, self.clock, self.guard),
            RunBacktest(self.market, self.sandbox, registry, self.clock, self.guard),
            registry,
            JobRunner(),
            max_wait_s=600.0,
            strategies=StrategyService(
                SqliteStrategyStore(db), self.sandbox, self.market, self.clock
            ),
            guard=self.guard,
        )
        self.server: FastMCP = build_mcp_server(tools)

    async def call(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        async with create_connected_server_and_client_session(self.server) as client:
            return await client.call_tool(name, arguments)

    async def download(self, end: int) -> None:
        await self.call(
            "download_data", {"symbol": "BTCUSDT", "timeframe": "1h", "start": T0, "end": end}
        )


def _recorder(seen: list[int]) -> Callable[[Candle, PortfolioView], list[dict[str, object]]]:
    def strategy(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        seen.append(candle.t)
        return []

    return strategy


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


def day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d")


def backtest_args(**extra: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"symbol": "BTCUSDT", "timeframe": "1h", "start": START, "end": FAR_END}
    args.update(extra)
    return args


async def test_cutoff_is_frozen_at_559h_and_is_seen_as_such(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    await rig.download(NOW1)
    await rig.call("run_backtest", backtest_args(code=CODE))
    assert f"data from {day(FROZEN)} on is hidden for BTCUSDT 1h" in text_of(
        await rig.call("get_guide", {})
    )


async def test_run_backtest_with_far_future_end_stops_before_the_cutoff(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    await rig.download(NOW1)
    result = await rig.call("run_backtest", backtest_args(code=CODE))
    assert not result.isError, text_of(result)
    structured = result.structuredContent or {}
    assert any("end clipped to" in w for w in structured["warnings"])
    assert rig.seen, "the strategy never ran"
    assert max(rig.seen) < FROZEN, f"a candle at/after cutoff was seen: {max(rig.seen)}"
    assert rig.seen[-1] == FROZEN - HOUR  # the last visible candle, nothing hidden is skipped


async def test_start_just_before_cutoff_runs_only_the_visible_candles(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    await rig.download(NOW1)
    result = await rig.call("run_backtest", backtest_args(code=CODE, start=FROZEN - 2 * HOUR))
    assert not result.isError, text_of(result)
    assert rig.seen == [FROZEN - 2 * HOUR, FROZEN - HOUR]


async def test_start_at_or_after_cutoff_is_refused_with_holdout_period(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    await rig.download(NOW1)
    for start in (FROZEN, T0 + 600 * HOUR):
        result = await rig.call("run_backtest", backtest_args(code=CODE, start=start))
        assert result.isError, f"start {start} was not refused"
        assert "holdout_period" in text_of(result)
    assert rig.seen == []


async def test_validate_strategy_never_sees_candles_at_or_after_cutoff(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    await rig.download(NOW1)
    result = await rig.call(
        "validate_strategy", {"code": CODE, "symbol": "BTCUSDT", "timeframe": "1h"}
    )
    assert not result.isError, text_of(result)
    assert rig.seen, "validate_strategy never stepped the strategy"
    assert max(rig.seen) < FROZEN, f"validate_strategy saw {max(rig.seen)}"


async def test_later_downloads_and_later_runs_keep_the_same_cutoff(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    await rig.download(NOW1)
    await rig.call("run_backtest", backtest_args(code=CODE))
    before = text_of(await rig.call("get_guide", {}))
    rig.clock.now_ms = NOW2
    await rig.download(NOW2)  # 200 more candles stored, all after the cutoff
    assert text_of(await rig.call("get_guide", {})) == before
    rig.seen.clear()
    result = await rig.call("run_backtest", backtest_args(code=CODE))
    assert not result.isError, text_of(result)
    assert rig.seen and max(rig.seen) < FROZEN
    rig.seen.clear()
    await rig.call("validate_strategy", {"code": CODE, "symbol": "BTCUSDT", "timeframe": "1h"})
    assert rig.seen and max(rig.seen) < FROZEN


async def test_run_views_do_not_reveal_hidden_dates_before_validate(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    await rig.download(NOW1)
    ran = await rig.call("run_backtest", backtest_args(code=CODE))
    run_id = (ran.structuredContent or {})["run_id"]
    views = [
        text_of(await rig.call("get_run", {"run_id": run_id, "detail": d}))
        for d in ("summary", "metrics", "trades", "logs", "request")
    ]
    views.append(text_of(await rig.call("list_runs", {})))
    views.append(text_of(await rig.call("compare_runs", {"run_ids": [run_id]})))
    limit = day(FROZEN)
    for view in views:
        for found in re.findall(r"\d{4}-\d{2}-\d{2}", view):
            assert found <= limit, f"a date after the cutoff is shown: {found}"


async def test_validate_on_holdout_only_uses_candles_from_the_cutoff(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    await rig.download(NOW1)
    ran = await rig.call("run_backtest", backtest_args(code=CODE))
    run_id = (ran.structuredContent or {})["run_id"]
    rig.seen.clear()
    result = await rig.call("validate_on_holdout", {"run_id": run_id})
    assert not result.isError, text_of(result)
    assert rig.seen and min(rig.seen) >= FROZEN
    assert "look 1 on this holdout" in text_of(result)


async def test_changing_the_share_clears_the_frozen_cutoff(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    await rig.download(NOW1)
    await rig.call("run_backtest", backtest_args(code=CODE))
    assert "data from" in text_of(await rig.call("get_guide", {}))
    rig.guard.set_holdout_pct(10.0)  # person-only path, not an MCP tool
    guide = text_of(await rig.call("get_guide", {}))
    assert "the cutoff is set at first use" in guide


# ---------------------------------------------------------------- 3. attempts


def _attempts(result: CallToolResult) -> int:
    match = re.search(r"\((\d+) attempts?\)", text_of(result))
    assert match, text_of(result)
    return int(match.group(1))


async def test_attempt_counts_for_repeat_rename_whitespace_seed_and_quote(tmp_path: Path) -> None:
    # flip_flop trades, so each run has metrics and an attempt Sharpe.
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=0.0, strategy=flip_flop)
    counts: dict[str, int] = {}
    counts["first"] = _attempts(await rig.call("run_backtest", backtest_args(code=CODE)))
    counts["repeat"] = _attempts(await rig.call("run_backtest", backtest_args(code=CODE)))
    await rig.call("save_strategy", {"name": "alpha", "code": CODE})
    counts["alpha"] = _attempts(await rig.call("run_backtest", backtest_args(strategy="alpha")))
    await rig.call("save_strategy", {"name": "beta", "code": CODE})
    counts["renamed"] = _attempts(await rig.call("run_backtest", backtest_args(strategy="beta")))
    counts["whitespace"] = _attempts(
        await rig.call("run_backtest", backtest_args(code=CODE + "\n"))
    )
    counts["seed"] = _attempts(await rig.call("run_backtest", backtest_args(code=CODE, seed=1)))
    counts["quote"] = _attempts(
        await rig.call("run_backtest", backtest_args(code=CODE, initial_quote=5000.0))
    )
    print("attempt counts", counts)  # shown with -s; the report quotes them
    assert counts["first"] == 1
    assert counts["repeat"] == 1
    assert counts["alpha"] == 1
    assert counts["renamed"] == 1
    assert counts["whitespace"] == 2
    assert counts["seed"] == 3
    assert counts["quote"] == 4


# ---------------------------------------------------------------- 4. tool schemas


async def test_no_tool_argument_can_change_the_holdout_or_reset_attempts(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    async with create_connected_server_and_client_session(rig.server) as client:
        tools = (await client.list_tools()).tools
    banned = {"holdout_pct", "holdout", "epoch", "reset", "reset_attempts", "attempts", "cutoff"}
    names_with_banned: list[str] = []
    for tool in tools:
        props = set((tool.inputSchema or {}).get("properties", {}).keys())
        if props & banned or any(b in tool.name for b in ("reset", "holdout_pct")):
            names_with_banned.append(f"{tool.name}:{sorted(props & banned)}")
    assert not names_with_banned, names_with_banned
    schemas = {t.name: json.dumps(t.inputSchema, sort_keys=True) for t in tools}
    assert "holdout" not in schemas["run_backtest"]
    assert "holdout" not in schemas["validate_strategy"]
    by_name = {t.name: t for t in tools}
    assert set(by_name["validate_on_holdout"].inputSchema["properties"]) == {"run_id"}
    print("tools:", sorted(by_name))


# ---------------------------------------------------------------- 5. summary limits


def _noisy_metrics() -> Metrics:
    candles = [
        Candle(t=T0 + i * HOUR, o=100.0, h=101.0, l=99.0, c=100.0 + i % 3, v=1.0) for i in range(40)
    ]
    metrics = compute_metrics(
        MetricsInput(
            equity=[(c.t, 10_000.0 + 3.0 * (i % 5)) for i, c in enumerate(candles)],
            candles=candles,
            fills=[],
            initial_equity=10_000.0,
            periods_per_year=24 * 365,
        )
    )
    return replace(metrics, deflated_sharpe=0.42, attempts=12)


def test_summary_with_all_warnings_fits_and_keeps_the_deflated_sharpe_line() -> None:
    metrics = _noisy_metrics()
    warnings = run_warnings(metrics, "unchecked", ["w" * 160 for _ in range(12)] + ["x" * 200])
    record = RunRecord(
        run_id="r-0000beef",
        request=BacktestRequest(
            code=CODE, symbol="BTCUSDT", timeframe="1h", start=T0, end=T0 + 40 * HOUR
        ),
        status=RunStatus.DONE,
        quote_asset="USDT",
        bars=40,
        metrics=metrics,
        warnings=warnings,
        timings={"queued": T0},
    )
    text = backtest_summary(record)
    print("summary:\n" + text, len(text), len(text.splitlines()))
    assert len(text.splitlines()) <= 15
    assert len(text) <= 1500
    assert "deflated Sharpe 42% (12 attempts)" in text
    assert "after 12 attempts on this data" in text  # the first warning is the DSR one
