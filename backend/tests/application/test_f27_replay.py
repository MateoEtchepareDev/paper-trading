"""F27 bar replay through ReplayService (AC1 to AC6), over the five hourly bars of f27_support.

Hand numbers: the bars close at 60,000; 60,200; 60,400; 60,600; 60,800 (b1 to b5). A limit buy of
0.1 BTC at 60,000 placed at b3 can fill on b4 (its low is 59,900). The maker fee is 0.1%, paid in
BTC: 0.1 x 0.001 = 0.0001 BTC, so 0.0999 BTC is kept. At 60,000 that fee is 6 USDT.
"""

from decimal import Decimal
from unittest.mock import patch

import pytest

from application.f27_support import (
    END,
    HOUR,
    SYMBOL,
    T0,
    build_rig,
    minute_candles,
)
from papertrading.application.replay import ReplayRequest, _SmallCandles
from papertrading.domain.errors import DomainError
from papertrading.domain.models import Balance

D = Decimal


def at(bar_number: int) -> int:
    """The open time of bar b<bar_number>."""
    return T0 + (bar_number - 1) * HOUR


def minutes() -> dict[str, list]:
    """One-minute candles for b1 to b5, each hour at its bar's close."""
    candles = []
    for k in range(1, 6):
        candles.extend(minute_candles(at(k), 60000.0 + 200.0 * (k - 1)))
    return {"1m": candles}


def request(at_bar: int = 3, **extra: object) -> ReplayRequest:
    return ReplayRequest(
        symbol=SYMBOL,
        timeframe="1h",
        start=T0,
        end=END,
        initial_quote=D("10000"),
        at=at(at_bar),
        **extra,  # type: ignore[arg-type]
    )


def balance(view: object, asset: str) -> Balance:
    found = [b for b in view.balances if b.asset == asset]  # type: ignore[attr-defined]
    return found[0] if found else Balance(asset, D(0), D(0))


def buy_limit_60000() -> dict[str, str]:
    return {
        "symbol": SYMBOL,
        "side": "BUY",
        "type": "LIMIT",
        "quantity": "0.1",
        "price": "60000",
        "time_in_force": "GTC",
    }


def error_code(exc: DomainError) -> str:
    return exc.info.code


async def test_start_at_b3_reveals_three_bars_and_funds_the_wallet(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    view = await service.start(request(3))
    assert (view.revealed, view.total) == (3, 5)
    assert balance(view, "USDT").free == D("10000")
    shown = await service.bars(view.row.replay_id, 200, None, ["sma3"])
    assert len(shown.bars) == 3
    # (60,000 + 60,200 + 60,400) / 3 = 60,200
    assert shown.indicators == {"sma3": 60200.0}


async def test_chart_never_returns_a_bar_after_the_cursor(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    view = await service.start(request(3))
    replay_id = view.row.replay_id
    everything = await service.bars(replay_id, 200, at(5) + HOUR)
    assert [c.t for c in everything.bars] == [at(1), at(2), at(3)]
    await service.step(replay_id, 1)
    after_step = await service.bars(replay_id, 200, None, ["sma3"])
    # (60,200 + 60,400 + 60,600) / 3 = 60,400
    assert after_step.indicators == {"sma3": 60400.0}
    assert len(after_step.bars) == 4


async def test_jump_back_is_refused_and_jump_forward_reveals(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    with pytest.raises(DomainError) as refused:
        await service.jump(replay_id, at(2))
    assert error_code(refused.value) == "replay.rewind"
    forward = await service.jump(replay_id, at(5))
    assert forward.revealed == 5


async def test_order_placed_at_b3_fills_on_b4_at_the_limit(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    placed = await service.place_order(replay_id, buy_limit_60000())
    assert placed.view.fills == 0
    assert len(placed.view.open_orders) == 1
    # Before the step: 10,000 - 6,000 locked = 4,000 free; 6,000 locked, no fill.
    assert balance(placed.view, "USDT").free == D("4000")
    assert balance(placed.view, "USDT").locked == D("6000")
    stepped = await service.step(replay_id, 1)
    assert stepped.revealed == 4
    assert stepped.fills == 1
    assert stepped.open_orders == []
    assert balance(stepped, "USDT").free == D("4000")
    assert balance(stepped, "USDT").locked == D("0")
    # 0.1 bought, 0.0001 BTC fee: 0.0999 BTC kept.
    assert balance(stepped, "BTC").free == D("0.0999")
    # Equity at the b4 close (60,600): 4,000 + 0.0999 x 60,600 = 10,053.94
    assert stepped.equity == D("10053.94")


async def test_stop_saves_a_replay_run_with_the_revealed_metrics(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    await service.place_order(replay_id, buy_limit_60000())
    await service.step(replay_id, 2)  # b4 fills the order; b5 is the cursor
    stopped = await service.stop(replay_id)
    record = stopped.record
    assert record.kind == "replay"
    assert record.metrics is not None
    assert record.metrics.attempts is None  # not an attempt
    # Equity at the b5 close (60,800): 4,000 + 0.0999 x 60,800 = 10,073.92
    assert record.metrics.final_equity == pytest.approx(10073.92)
    # (10,073.92 - 10,000) / 10,000 = 0.7392 %
    assert record.metrics.total_return_pct == pytest.approx(0.7392)
    # The fee: 0.0001 BTC at 60,000 = 6 USDT.
    assert record.metrics.fees_paid == pytest.approx(6.0)
    saved = await rig.registry.find(record.run_id)
    assert saved is not None and saved.kind == "replay"


async def test_restart_keeps_cursor_wallet_and_open_orders_without_double_fills(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    first = rig.service()
    replay_id = (await first.start(request(3))).row.replay_id
    await first.place_order(replay_id, buy_limit_60000())
    restarted = rig.service()  # a new service over the same database
    status = await restarted.status(replay_id)
    assert status.revealed == 3
    assert len(status.open_orders) == 1
    assert balance(status, "USDT").locked == D("6000")
    stepped = await restarted.step(replay_id, 1)
    assert stepped.fills == 1  # one fill, not two
    assert balance(stepped, "BTC").free == D("0.0999")


async def test_limits_and_refusals(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    # No stored candles before the first bar: refused before any session is opened.
    with pytest.raises(DomainError) as no_data:
        await service.start(
            ReplayRequest(SYMBOL, "1h", T0 - 10 * HOUR, T0 - 5 * HOUR, at=T0 - 6 * HOUR)
        )
    assert error_code(no_data.value) == "replay.no_data"
    ids = [(await service.start(request(3))).row.replay_id for _ in range(5)]
    with pytest.raises(DomainError) as limit:
        await service.start(request(3))
    assert error_code(limit.value) == "replay.limit"
    with pytest.raises(DomainError) as too_many_steps:
        await service.step(ids[0], 501)
    assert error_code(too_many_steps.value) == "replay.too_many_bars"
    with pytest.raises(DomainError) as too_many_bars:
        await service.bars(ids[0], 201)
    assert error_code(too_many_bars.value) == "replay.too_many_bars"


async def test_a_stopped_replay_refuses_changes_and_stays_readable(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    await service.stop(replay_id)
    for refused in (
        service.step(replay_id, 1),
        service.jump(replay_id, at(5)),
        service.place_order(replay_id, buy_limit_60000()),
        service.stop(replay_id),
    ):
        with pytest.raises(DomainError) as closed:
            await refused
        assert error_code(closed.value) == "replay.closed"
    status = await service.status(replay_id)
    assert status.row.status == "stopped"
    assert status.revealed == 3


async def test_the_magnifier_reads_only_the_bar_being_matched(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite", minutes())
    await rig.market.download(SYMBOL, "1m", at(3), at(3) + HOUR)
    with patch.object(rig.market, "load", wraps=rig.market.load) as spy:
        reader = _SmallCandles(rig.market, SYMBOL, "1h")
        found = reader.get(at(3))
    # One hour of one-minute candles: 60 reads, from b3 only.
    assert found is not None and len(found) == 60
    spy_calls = [c.args for c in spy.call_args_list if c.args[1] == "1m"]
    assert spy_calls == [(SYMBOL, "1m", at(3), at(3) + HOUR)]


async def test_steps_with_the_magnifier_read_no_later_small_candles(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite", minutes())
    await rig.market.download(SYMBOL, "1m", at(3), END)
    service = rig.service()
    replay_id = (await service.start(request(3, bar_magnifier=True))).row.replay_id
    with patch.object(rig.market, "load", wraps=rig.market.load) as spy:
        await service.step(replay_id, 1)
    reads = [c.args for c in spy.call_args_list if c.args[1] == "1m"]
    assert all(args[2] < at(5) for args in reads)  # nothing from b5 on


async def test_fills_show_only_the_fill_up_to_the_cursor(tmp_path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    service = rig.service()
    replay_id = (await service.start(request(3))).row.replay_id
    placed = await service.place_order(replay_id, buy_limit_60000())
    before = await service.status(replay_id)
    assert before.to_dict()["fill_rows"] == []
    stepped = await service.step(replay_id, 1)
    # Hand numbers: filled on b4 (its open time) at 60,000, 0.1 BTC, fee 0.0001 BTC.
    assert stepped.to_dict()["fill_rows"] == [
        {
            "time": at(4),
            "side": "BUY",
            "quantity": "0.1",
            "price": "60000",
            "fee": "0.0001",
            "fee_asset": "BTC",
            "order_id": placed.order.order_id,
            "trade_id": stepped.to_dict()["fill_rows"][0]["trade_id"],
        }
    ]
    later = await service.step(replay_id, 1)
    assert later.fills == 1
    assert [row["time"] for row in later.to_dict()["fill_rows"]] == [at(4)]
