"""F27 phase A tester: the acceptance criteria of bar replay, checked by hand.

Bars (1-hour BTCUSDT, b1 to b5), from f27_support:
  open:  60,000  60,000  60,200  60,400  60,600
  high:  60,100  60,250  60,450  60,650  60,850
  low:   59,900  59,950  60,100  59,900  60,550
  close: 60,000  60,200  60,400  60,600  60,800

Hand numbers used below:
  SMA3 at b3 = (60,000 + 60,200 + 60,400) / 3 = 60,200; at b4 = 60,400; at b5 = 60,600.
  SMA2 at b3 = (60,200 + 60,400) / 2 = 60,300; at b4 = 60,500; at b5 = 60,700.
  EMA2 (alpha = 2/3, seeded with the first close):
      b1 60,000; b2 = 2/3 x 60,200 + 1/3 x 60,000 = 60,133.33
      b3 = 2/3 x 60,400 + 1/3 x 60,133.33 = 60,311.11
      b4 = 2/3 x 60,600 + 1/3 x 60,311.11 = 60,503.70
      b5 = 2/3 x 60,800 + 1/3 x 60,503.70 = 60,701.23
  RSI2 at b3: both changes are +200, so losses are 0 and RSI = 100.
Order: limit buy 0.1 BTC at 60,000 placed at b3 (cursor). It fills on b4 (low 59,900) at 60,000.
  Cost 6,000 USDT. Fee 0.1% of 0.1 BTC = 0.0001 BTC, paid in BTC, so 0.0999 BTC is kept.
  USDT free 10,000 - 6,000 = 4,000.00. Fee in USDT: 0.0001 x 60,000 = 6.00.
  Equity at b3 (before the fill) = 4,000 + 6,000 locked = 10,000.00 (no BTC held).
  Equity at b4 close (60,600) = 4,000 + 0.0999 x 60,600 = 4,000 + 6,053.94 = 10,053.94.
  Equity at b5 close (60,800) = 4,000 + 0.0999 x 60,800 = 4,000 + 6,073.92 = 10,073.92.
  Return = 73.92 / 10,000 = 0.7392 %, which rounds to +0.74 %.
  The spec's 10,072.72 would need 0.0999 x P = 6,072.72, so P = 60,799.27, which is not a bar
  close. The builder's 10,073.92 (+0.74 %) is the right one.
"""

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from application.f22_support import ADMIN_TOKEN
from application.f27_support import (
    END,
    HOUR,
    SYMBOL,
    T0,
    build_rig,
    minute_candles,
    services_for,
)
from application.paper_support import Clock, make_book
from application.test_run_backtest import FakeSandbox
from papertrading.adapters.inbound.mcp.replay_tools import ReplayTools
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.rest.security import allowed_names, mcp_transport_security
from papertrading.application.replay import ReplayRequest, ReplayService
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunStatus
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.errors import DomainError
from papertrading.domain.models import Candle
from papertrading.main import build_bot_tools, build_tools, create_app

D = Decimal
BASE_URL = "http://127.0.0.1:8710"  # the same base URL as the REST tests use
BUY_LIMIT: dict[str, str] = {
    "symbol": SYMBOL,
    "side": "BUY",
    "type": "LIMIT",
    "quantity": "0.1",
    "price": "60000",
    "time_in_force": "GTC",
}


def at(bar_number: int) -> int:
    """The open time of bar b<bar_number>."""
    return T0 + (bar_number - 1) * HOUR


def request(at_bar: int = 3, **extra: Any) -> ReplayRequest:
    return ReplayRequest(
        symbol=SYMBOL,
        timeframe="1h",
        start=T0,
        end=END,
        initial_quote=D("10000"),
        at=at(at_bar),
        **extra,
    )


def code_of(exc: BaseException) -> str:
    info = getattr(exc, "info", None)
    return "" if info is None else str(info.code)


def mcp_server(services: Any) -> Any:
    return build_mcp_server(
        build_tools(services),
        mcp_transport_security(allowed_names(())),
        replay=ReplayTools(services.replay),
    )


def buy_limit_at_b3(candle: Candle, view: PortfolioView) -> list[Mapping[str, object]]:
    """A backtest strategy that places the same limit buy as the replay, after bar b3."""
    return [BUY_LIMIT] if candle.t == at(3) else []


# 1. No future leak


async def test_after_each_step_no_bar_past_the_cursor_reaches_bars_or_indicators(
    tmp_path: Path,
) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    # Cursor b3: SMA2 is 60,300 (a leak of b4 would give 60,500), EMA2 is 60,311.11.
    expected = {3: (60200.0, 60300.0, 60311.11), 4: (60400.0, 60500.0, 60503.70)}
    for cursor in (3, 4):
        if cursor == 4:
            await service.step(replay_id, 1)
        shown = await service.bars(replay_id, 200, None, ["sma3", "sma2", "ema2", "rsi2"])
        assert len(shown.bars) == cursor
        assert max(c.t for c in shown.bars) == at(cursor)
        sma3, sma2, ema2 = expected[cursor]
        assert shown.indicators["sma3"] == pytest.approx(sma3)
        assert shown.indicators["sma2"] == pytest.approx(sma2)
        assert shown.indicators["ema2"] == pytest.approx(ema2, rel=1e-5)
        assert shown.view.time == at(cursor)
    # RSI2 at b3 and b4 are both 100: every change is an up move, so there are no losses.
    assert shown.indicators["rsi2"] == pytest.approx(100.0)


async def test_bars_to_a_future_time_and_status_stop_at_the_cursor(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    future = await service.bars(replay_id, 200, at(5) + HOUR, ["sma3"])
    assert [c.t for c in future.bars] == [at(1), at(2), at(3)]
    # With `to` at b4 the cursor is still b3, so SMA3 is over b1..b3 only: 60,200.
    assert future.indicators["sma3"] == pytest.approx(60200.0)
    status = await service.status(replay_id)
    assert (status.revealed, status.total, status.time) == (3, 5, at(3))


async def test_equity_uses_the_cursor_close_not_the_next_bar(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    placed = await service.place_order(replay_id, BUY_LIMIT)
    assert placed.view.equity == D("10000")  # no BTC yet; 4,000 free + 6,000 locked
    stepped = await service.step(replay_id, 1)  # b4 fills the order
    assert stepped.equity == D("10053.94")  # 60,600 close, not 60,800
    closed = await service.step(replay_id, 1)  # b5
    assert closed.equity == D("10073.92")


async def test_jump_past_the_end_and_steps_past_the_end_reveal_no_more(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    jumped = await service.jump(replay_id, at(5) + 5 * HOUR)
    assert (jumped.revealed, jumped.total, jumped.at_end) == (5, 5, True)
    shown = await service.bars(replay_id, 200, None)
    assert shown.bars[-1].t == at(5)
    after_end = await service.step(replay_id, 3)
    assert after_end.revealed == 5


async def test_a_one_minute_replay_reveals_no_minute_after_its_cursor(tmp_path: Path) -> None:
    """The timeframe path: a replay on 1m is its own session. Its cursor is b3 at 10:00 minutes."""
    flat = [c for k in range(1, 6) for c in minute_candles(at(k), 60000.0 + 200.0 * (k - 1))]
    rig = await build_rig(tmp_path / "db.sqlite", {"1m": flat})
    await rig.market.download(SYMBOL, "1m", T0, END)
    service = rig.service()
    # Minutes from T0 up to and including at(3): 2 x 60 + 1 = 121 candles.
    started = await service.start(
        ReplayRequest(SYMBOL, "1m", T0, END, initial_quote=D("10000"), at=at(3))
    )
    assert started.revealed == 121
    assert started.time == at(3)
    shown = await service.bars(started.row.replay_id, 200, None, ["sma2"])
    assert shown.bars[-1].t == at(3)
    # SMA2 over the last two revealed minutes: b2's last minute (60,200) and b3's first (60,400),
    # (60,200 + 60,400) / 2 = 60,300. A leak of b4's minutes would give (60,400 + 60,600) / 2.
    assert shown.indicators["sma2"] == pytest.approx(60300.0)


async def test_a_jump_before_the_cursor_is_refused_on_every_surface(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    for earlier in (at(1), at(2), T0 - HOUR):
        with pytest.raises(DomainError) as refused:
            await service.jump(replay_id, earlier)
        assert code_of(refused.value) == "replay.rewind"
    status = await service.status(replay_id)
    assert status.revealed == 3


# 2. The spec's b5 example


async def test_spec_b5_equity_is_10073_92_and_the_spec_figure_is_wrong(tmp_path: Path) -> None:
    # 0.0999 x 60,800 = 6,073.92 (6,080 - 6.08), so 4,000 + 6,073.92 = 10,073.92.
    assert D("4000") + D("0.0999") * D("60800") == D("10073.92")
    assert D("4000") + D("0.0999") * D("60800") != D("10072.72")
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    await service.place_order(replay_id, BUY_LIMIT)
    await service.step(replay_id, 2)
    stopped = await service.stop(replay_id)
    metrics = stopped.record.metrics
    assert metrics is not None
    assert metrics.final_equity == pytest.approx(10073.92)
    # 73.92 / 10,000 = 0.7392 %, so +0.74 % at two decimals.
    assert metrics.total_return_pct == pytest.approx(0.7392)
    assert metrics.total_return_pct is not None
    assert round(metrics.total_return_pct, 2) == pytest.approx(0.74)
    assert metrics.fees_paid == pytest.approx(6.0)


# 3. Fills and equity match a normal backtest


async def test_a_replay_and_a_backtest_over_the_same_bars_give_the_same_fills_and_equity(
    tmp_path: Path,
) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(ReplayRequest(SYMBOL, "1h", T0, END, at=at(1)))).row.replay_id
    await service.step(replay_id, 2)  # reveal b2, b3
    await service.place_order(replay_id, BUY_LIMIT)  # at the cursor b3
    await service.step(replay_id, 2)  # b4, b5
    replayed = (await service.stop(replay_id)).record

    backtests = RunBacktest(
        rig.market,
        FakeSandbox(buy_limit_at_b3),
        rig.registry,
        rig.clock.__call__,
        rig.guard,
    )
    backtest = await backtests.execute(
        BacktestRequest(code="pass", symbol=SYMBOL, timeframe="1h", start=T0, end=END)
    )
    assert backtest.status is RunStatus.DONE, backtest.error

    def fills(record: Any) -> list[tuple[Any, ...]]:
        return [
            (f.order_id, f.price, f.qty, f.commission, f.commission_asset, f.is_maker)
            for f in record.fills
        ]

    # One maker fill at 60,000 for 0.1 BTC, fee 0.0001 BTC.
    assert len(fills(backtest)) == 1
    assert fills(replayed) == fills(backtest)
    assert [(p.time, p.equity) for p in replayed.equity_curve] == [
        (p.time, p.equity) for p in backtest.equity_curve
    ]
    assert backtest.metrics is not None and replayed.metrics is not None
    assert replayed.metrics.final_equity == pytest.approx(10073.92)
    assert backtest.metrics.final_equity == pytest.approx(10073.92)


# 4. Restart mid-replay


async def test_restart_before_every_call_gives_the_same_state_and_no_double_fill(
    tmp_path: Path,
) -> None:
    live_rig = await build_rig(tmp_path / "a.sqlite")
    restart_rig = await build_rig(tmp_path / "b.sqlite")
    live = live_rig.service()
    replay_id = (await live.start(request(3))).row.replay_id
    assert (await restart_rig.service().start(request(3))).row.replay_id == replay_id

    async def act(service: ReplayService, action: str) -> dict[str, Any]:
        if action == "place":
            return (await service.place_order(replay_id, BUY_LIMIT)).view.to_dict()
        return (await service.step(replay_id, 1)).to_dict()

    for action in ("place", "step", "step"):
        expected = await act(live, action)
        fresh = restart_rig.service()  # a new service over the same database, before the call
        got = await act(fresh, action)
        assert got == expected, action
        assert (await restart_rig.service().status(replay_id)).to_dict() == (
            await live.status(replay_id)
        ).to_dict()
    final = (await restart_rig.service().status(replay_id)).to_dict()
    assert final["fills"] == 1  # one fill, not two
    assert final["revealed"] == 5 and final["open_orders"] == []
    # Hand check: USDT free 4,000, BTC free 0.0999 (fee 0.0001), equity 10,073.92 at b5.
    assert final["equity"] == "10073.92"


async def test_a_restart_after_stop_keeps_the_stopped_state(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    first = rig.service()
    replay_id = (await first.start(request(3))).row.replay_id
    await first.place_order(replay_id, BUY_LIMIT)
    await first.step(replay_id, 2)
    stopped = (await first.stop(replay_id)).to_dict()
    after = rig.service()
    status = (await after.status(replay_id)).to_dict()
    assert status["status"] == "stopped"
    assert status["run_id"] == stopped["run"]["run_id"]
    assert status["balances"] == stopped["replay"]["balances"]
    with pytest.raises(DomainError) as closed:
        await after.step(replay_id, 1)
    assert code_of(closed.value) == "replay.closed"


# 5. Limits and refusals


async def test_the_session_limit_counts_open_sessions_only(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    ids = [(await service.start(request(3))).row.replay_id for _ in range(5)]
    with pytest.raises(DomainError) as sixth:
        await service.start(request(3))
    assert code_of(sixth.value) == "replay.limit"
    await service.stop(ids[0])  # 4 open now
    reopened = await service.start(request(3))  # 5 open again
    with pytest.raises(DomainError) as again:
        await service.start(request(3))
    assert code_of(again.value) == "replay.limit"
    assert reopened.row.status == "open"


async def test_step_bounds(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(1))).row.replay_id  # cursor b1, 4 bars left
    for bad in (0, -1):
        with pytest.raises(DomainError) as low:
            await service.step(replay_id, bad)
        assert code_of(low.value) == "invalid_request"
        assert low.value.info.location == "n"
    with pytest.raises(DomainError) as high:
        await service.step(replay_id, 501)
    assert code_of(high.value) == "replay.too_many_bars"
    assert (await service.status(replay_id)).revealed == 1  # the refused step moved nothing
    # 500 is allowed; only 4 bars are left, so the cursor stops at b5.
    done = await service.step(replay_id, 500)
    assert (done.revealed, done.at_end) == (5, True)


async def test_bars_and_indicator_bounds(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    for limit in (0, -4):
        with pytest.raises(DomainError) as low:
            await service.bars(replay_id, limit)
        assert code_of(low.value) == "invalid_request"
    with pytest.raises(DomainError) as high:
        await service.bars(replay_id, 201)
    assert code_of(high.value) == "replay.too_many_bars"
    assert len((await service.bars(replay_id, 200)).bars) == 3
    for name in ("sma1", "sma501", "rsi1", "foo3", "sma"):
        with pytest.raises(DomainError) as bad:
            await service.bars(replay_id, 10, None, [name])
        assert code_of(bad.value) == "invalid_request", name
    # SMA500 is allowed; with 3 bars there are too few closes, so the value is None.
    allowed = await service.bars(replay_id, 10, None, ["sma500"])
    assert allowed.indicators == {"sma500": None}


async def test_a_stopped_replay_refuses_every_write(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    placed = await service.place_order(replay_id, BUY_LIMIT)
    await service.stop(replay_id)
    refusals = (
        service.step(replay_id, 1),
        service.jump(replay_id, at(5)),
        service.place_order(replay_id, BUY_LIMIT),
        service.cancel_order(replay_id, placed.order.order_id),
        service.stop(replay_id),
    )
    for refused in refusals:
        with pytest.raises(DomainError) as closed:
            await refused
        assert code_of(closed.value) == "replay.closed"
    status = await service.status(replay_id)
    assert status.revealed == 3
    assert (await service.bars(replay_id, 10)).view.row.status == "stopped"


async def test_start_field_errors_name_the_field(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    cases = {
        "timeframe": ReplayRequest(SYMBOL, "7m", T0, END),
        "start": ReplayRequest(SYMBOL, "1h", END, T0),
        "initial_quote": ReplayRequest(SYMBOL, "1h", T0, END, initial_quote=D("0")),
        "at": ReplayRequest(SYMBOL, "1h", T0, END, at=END),
    }
    for field, bad in cases.items():
        with pytest.raises(DomainError) as refused:
            await service.start(bad)
        assert code_of(refused.value) == "invalid_request", field
        assert refused.value.info.location == field
    with pytest.raises(DomainError) as no_data:
        await service.start(ReplayRequest(SYMBOL, "1h", T0 - 10 * HOUR, T0 - 5 * HOUR))
    assert code_of(no_data.value) == "replay.no_data"


async def test_order_field_errors_name_the_field(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    for field, value in (
        ("stop_loss", "59000"),  # not an order field
        ("side", "UP"),
        ("quantity", "abc"),
        ("quantity", "NaN"),
    ):
        intent = {**BUY_LIMIT, field: value}
        with pytest.raises(DomainError) as refused:
            await service.place_order(replay_id, intent)
        assert refused.value.info.location == field, field
    status = await service.status(replay_id)
    assert status.open_orders == []  # nothing was placed by the refused orders


async def test_rest_refuses_a_nan_initial_quote_as_invalid_request(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    with TestClient(
        create_app(services_for(rig)), base_url=BASE_URL, raise_server_exceptions=False
    ) as client:
        # httpx will not encode NaN, so the raw JSON literal NaN (which Python's json accepts)
        # is sent as the body.
        raw = (
            f'{{"symbol": "{SYMBOL}", "timeframe": "1h", "start": {T0}, "end": {END}, '
            f'"initial_quote": NaN, "at": {at(3)}}}'
        )
        response = client.post(
            "/api/replay", content=raw, headers={"content-type": "application/json"}
        )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


async def test_an_infinite_initial_quote_is_refused(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    with pytest.raises(DomainError) as refused:
        await service.start(
            ReplayRequest(SYMBOL, "1h", T0, END, initial_quote=D("Infinity"), at=at(3))
        )
    assert code_of(refused.value) == "invalid_request"


async def test_rest_missing_fields_are_validation_errors(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    with TestClient(create_app(services_for(rig)), base_url=BASE_URL) as client:
        missing = client.post("/api/replay", json={"timeframe": "1h", "start": T0, "end": END})
        assert missing.status_code == 400  # the app's validation handler, not a bare 422
        assert "symbol" in missing.text
        negative = client.post(
            "/api/replay",
            json={"symbol": SYMBOL, "timeframe": "1h", "start": -1, "end": END},
        )
        assert negative.status_code == 400
        assert "start" in negative.text
        started = client.post(
            "/api/replay",
            json={"symbol": SYMBOL, "timeframe": "1h", "start": T0, "end": END, "at": at(3)},
        ).json()
        bad_step = client.post(f"/api/replay/{started['replay_id']}/step", json={"n": 0})
        assert bad_step.status_code == 400
        assert bad_step.json()["error"]["code"] == "invalid_request"


# 6. MCP through the real protocol


def _structured(result: CallToolResult) -> dict[str, Any]:
    assert result.structuredContent is not None
    return cast(dict[str, Any], result.structuredContent)


def _text_of(result: CallToolResult) -> str:
    return "".join(getattr(part, "text", "") for part in result.content)


async def test_mcp_drives_one_session_step_by_step_over_the_protocol(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    services = services_for(rig)
    assert services.replay is not None
    async with create_connected_server_and_client_session(mcp_server(services)) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert {f"replay_{name}" for name in ("start", "status", "step", "jump", "bars")} <= names

        started = await client.call_tool(
            "replay_start",
            {
                "symbol": SYMBOL,
                "timeframe": "1h",
                "start": T0,
                "end": END,
                "initial_quote": 10000.0,
                "at": at(3),
            },
        )
        assert not started.isError, _text_of(started)
        replay_id = _structured(started)["replay_id"]
        assert (_structured(started)["revealed"], _structured(started)["total"]) == (3, 5)

        bars = await client.call_tool(
            "replay_bars",
            {"replay_id": replay_id, "limit": 10, "indicators": ["sma3", "sma2", "rsi2"]},
        )
        assert not bars.isError, _text_of(bars)
        # The chart at b3: three bars, SMA3 60,200, SMA2 60,300, RSI2 100.
        assert len(_structured(bars)["bars"]) == 3
        assert _structured(bars)["indicators"] == {
            "sma3": pytest.approx(60200.0),
            "sma2": pytest.approx(60300.0),
            "rsi2": pytest.approx(100.0),
        }

        placed = await client.call_tool(
            "replay_place_order", {"replay_id": replay_id, "order": BUY_LIMIT}
        )
        assert not placed.isError, _text_of(placed)
        assert _structured(placed)["replay"]["fills"] == 0

        rewind = await client.call_tool("replay_jump", {"replay_id": replay_id, "time": at(2)})
        assert rewind.isError
        assert "replay.rewind" in _text_of(rewind)

        stepped = await client.call_tool("replay_step", {"replay_id": replay_id, "n": 1})
        assert not stepped.isError, _text_of(stepped)
        view = _structured(stepped)
        assert (view["revealed"], view["fills"]) == (4, 1)
        balances = {b["asset"]: b for b in view["balances"]}
        assert (balances["USDT"]["free"], balances["USDT"]["locked"]) == ("4000", "0")
        assert (balances["BTC"]["free"], balances["BTC"]["locked"]) == ("0.0999", "0")
        assert view["equity"] == "10053.94"

        jumped = await client.call_tool(
            "replay_jump",
            {"replay_id": replay_id, "time": "2024-01-01T04:00:00Z"},  # the start of b5
        )
        assert not jumped.isError, _text_of(jumped)
        assert (_structured(jumped)["revealed"], _structured(jumped)["at_end"]) == (5, True)
        assert _structured(jumped)["equity"] == "10073.92"

        stopped = await client.call_tool("replay_stop", {"replay_id": replay_id})
        assert not stopped.isError, _text_of(stopped)
        run = _structured(stopped)["run"]
        assert run["kind"] == "replay"
        assert run["final_equity"] == pytest.approx(10073.92)
        assert run["total_return_pct"] == pytest.approx(0.7392)
        assert run["fees_paid"] == pytest.approx(6.0)

        after = await client.call_tool("replay_step", {"replay_id": replay_id, "n": 1})
        assert after.isError
        assert "replay.closed" in _text_of(after)


NON_FINITE = ("NaN", "Infinity", "-Infinity")
# route, JSON template with {value} where the number goes, the field named in the refusal, code
REST_CASES: list[tuple[str, str, str, str]] = [
    (
        "/api/replay",
        f'{{"symbol": "{SYMBOL}", "timeframe": "1h", "start": {T0}, "end": {END}, '
        f'"initial_quote": {{value}}, "at": {at(3)}}}',
        "initial_quote",
        "invalid_request",
    ),
    (
        "/api/runs",
        f'{{"symbol": "{SYMBOL}", "timeframe": "1h", "start": {T0}, "end": {END}, '
        '"code": "x", "initial_quote": {value}}',
        "initial_quote",
        "invalid_request",
    ),
    (
        "/api/bots/backtest",
        f'{{"bot": "grid", "symbol": "{SYMBOL}", "timeframe": "1h", "start": {T0}, '
        f'"end": {END}, "initial_quote": "{{value}}"}}',
        "initial_quote",
        "invalid_request",
    ),
    ("/api/wallet/top-up", '{"asset": "USDT", "amount": "{value}"}', "amount", "order_shape"),
]
# tool, arguments without the number, the number's field
MCP_CASES: list[tuple[str, dict[str, Any], str]] = [
    (
        "replay_start",
        {"symbol": SYMBOL, "timeframe": "1h", "start": T0, "end": END},
        "initial_quote",
    ),
    (
        "run_backtest",
        {"symbol": SYMBOL, "timeframe": "1h", "start": T0, "end": END, "code": "x"},
        "initial_quote",
    ),
    (
        "backtest_bot",
        {"bot": "grid", "symbol": SYMBOL, "timeframe": "1h", "start": T0, "end": END},
        "initial_quote",
    ),
]


def full_mcp_server(services: Any) -> Any:
    return build_mcp_server(
        build_tools(services),
        mcp_transport_security(allowed_names(())),
        bots=build_bot_tools(services),
        replay=ReplayTools(services.replay),
    )


@pytest.mark.parametrize("value", NON_FINITE)
@pytest.mark.parametrize(("route", "template", "field", "code"), REST_CASES)
async def test_non_finite_numbers_are_refused_on_every_rest_route(
    tmp_path: Path, route: str, template: str, field: str, code: str, value: str
) -> None:
    """NaN and Infinity are refused with a 400 that names the field and starts or funds nothing.
    The MCP tools are checked in the test below."""
    rig = await build_rig(tmp_path / "db.sqlite")
    services = services_for(rig)
    if route.startswith("/api/wallet"):
        book, _, _ = make_book(tmp_path / "paper.sqlite", Clock(T0))
        services = replace(services, paper=book, trading=Trading(book), wallets=WalletService(book))
    with TestClient(
        create_app(services), base_url=BASE_URL, raise_server_exceptions=False
    ) as client:
        response = client.post(
            route,
            content=template.replace("{value}", value),
            headers={"content-type": "application/json", "authorization": f"Bearer {ADMIN_TOKEN}"},
        )
    assert response.status_code == 400, (route, response.text)
    error = response.json()["error"]
    assert error["code"] == code, (route, response.text)
    assert error["details"]["location"] == field, (route, response.text)


@pytest.mark.parametrize(("tool", "arguments", "field"), MCP_CASES)
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
async def test_non_finite_numbers_are_refused_on_every_mcp_tool(
    tmp_path: Path, tool: str, arguments: dict[str, Any], field: str, value: float
) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    services = services_for(rig)
    async with create_connected_server_and_client_session(full_mcp_server(services)) as client:
        result = await client.call_tool(tool, {**arguments, field: value})
    assert result.isError, tool
    assert field in _text_of(result), tool
