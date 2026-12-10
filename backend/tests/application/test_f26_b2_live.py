"""F26 B2: a live Futures Grid and its backtest on the same scripted prices give the same fills, and
a liquidation of a live bot stops it.

The live run is the real bot source (FUTURES_GRID_CODE) in the in-process sandbox, started through
LiveControl on the futures account (funded from the futures wallet). Candles are served by time
(the poll of candle i runs at its close). Trade prints and books go to the futures matcher before
each poll, so resting limits fill as they do on the stream, and marks go to FuturesLive.on_mark.

Scripted path (neutral, start at 140, levels 100, 150, 200; see test_f26_b2_grid):
- candle 600 (start): flat at 140. The orders are BUY 4 at 100, SELL 4 at 150, SELL 3 at 200.
- candle 601: a print of 4 BTC at 99 fills the buy at 100. The answer, SELL 4 at 150, is rested.
- candle 602: a print of 4 BTC at 151 fills the sell at 150: a grid of 4 x 50 = 200. BUY 4 at 100
  is rested again.
- candle 603: flat at 151.
Hand numbers: fills BUY 4 at 100 and SELL 4 at 150; position 0; open orders SELL 3 at 200 and
BUY 4 at 100; grid profit 200. The backtest of the same candles gives the same fills.

Liquidation (leverage 20, the same investment): the buy is 80 at 100 (pair 0 at 12,000 of
notional). Its isolated margin is 400, and LP = (400 - 80 x 100) / (80 x (0.004 - 1)) = 95.3815.
A mark of 95 before candle 602 liquidates it, and the live run stops with reason "liquidation".
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from application.f21_support import InProcessSandbox
from application.f25_match_support import NoHistory, ScriptedStream
from application.f25_support import SYMBOLS, TABLE_A
from application.f25_support import book as bracket_book
from application.f26_b2_support import (
    base_params,
    futures_fills,
    futures_open,
    path,
    run_futures_bot,
)
from application.paper_support import ZERO_FEES, Clock, book_event, make_book
from application.paper_support import trade as print_trade
from application.test_f16_live import NOW, FakeCandles, at, closed_at
from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.application.futures_matching import FuturesLive
from papertrading.application.live_control import LiveControl, RunView, StartRequest
from papertrading.application.ports import MarkUpdate
from papertrading.bots.futures_grid import FUTURES_GRID_CODE
from papertrading.bots.numbers import futures_grid_numbers
from papertrading.bots.params import FUTURES_GRID, strategy_params, validate_bot_params
from papertrading.domain.models import Candle, Side

D = Decimal
SYMBOL = "BTCUSDT"
FIRST = 600
GRID_ROWS = {
    FIRST: (140, 140, 140, 140),
    FIRST + 1: (140, 140, 99, 100),
    FIRST + 2: (140, 151, 140, 151),
    FIRST + 3: (151, 151, 151, 151),
}
# A print fills the resting orders it crosses; the prints are 4 BTC, the size of each order.
GRID_PRINTS = {
    FIRST + 1: [(D("99"), Side.SELL, "4")],
    FIRST + 2: [(D("151"), Side.BUY, "4")],
}
CRASH_ROWS = {
    FIRST: (140, 140, 140, 140),
    FIRST + 1: (140, 140, 99, 100),
    FIRST + 2: (100, 100, 96, 96),
}
CRASH_PRINTS = {FIRST + 1: [(D("99"), Side.SELL, "80")]}
CRASH_MARK = D("95")


class RowsCandles(FakeCandles):
    """The candles of a path by index; other indices close at 100."""

    def __init__(self, rows: Mapping[int, tuple[float, float, float, float]]) -> None:
        super().__init__()
        self.rows = rows

    def candle(self, index: int) -> Candle:
        o, h, low, c = self.rows.get(index, (100, 100.5, 99.5, 100))
        return Candle(t=at(index), o=o, h=h, l=low, c=c, v=1.0)


@dataclass
class LiveRig:
    clock: Clock
    control: LiveControl
    futures: FuturesLive
    paper: object

    async def close(self) -> None:
        await self.futures.close()
        await self.control.close()
        await self.paper.close()  # type: ignore[attr-defined]


async def _symbols() -> dict[str, object]:
    return dict(SYMBOLS)


async def _no_sleep(seconds: float) -> None:
    return None


async def _rig(tmp_path: Path, rows: Mapping[int, tuple[float, float, float, float]]) -> LiveRig:
    feed = RowsCandles(rows)
    clock = Clock(NOW)
    db_path = tmp_path / "db.sqlite"
    db = Database(db_path)
    paper, _, _ = make_book(
        db_path, clock, fees={SYMBOL: ZERO_FEES}, initial={"USDT": D("1000")}, db=db
    )
    control = LiveControl(
        paper, SqliteLiveStore(db), InProcessSandbox(), feed, None, clock, 3, _no_sleep
    )
    futures = FuturesLive(
        SqliteFuturesJournal(Database(tmp_path / "futures.sqlite")),
        _symbols,  # pyright: ignore[reportArgumentType]
        lambda: bracket_book(TABLE_A),
        ScriptedStream,
        FakeMarkStream([]),
        NoHistory(),
        paper.wallets,
        clock,
        fees=ZERO_FEES,
    )
    await futures.start()
    control.attach_futures(futures)
    paper.wallets.futures.credit("USDT", D("1800"))
    return LiveRig(clock, control, futures, paper)


async def _book(rig: LiveRig, t: int) -> None:
    await rig.futures.service.handle(book_event(t, [("141", "1000")], [("139", "1000")]))


async def _start(rig: LiveRig, leverage: int) -> RunView:
    await _book(rig, NOW - 1_000)
    values = validate_bot_params(FUTURES_GRID, base_params(leverage=leverage))
    return await rig.control.start(
        StartRequest(
            symbol=SYMBOL,
            timeframe="1m",
            quote=D("1800"),
            code=FUTURES_GRID_CODE,
            params=dict(strategy_params(FUTURES_GRID, values)),
            label="bot.futures_grid",
            market="futures",
            leverage=leverage,
            stop_on_liquidation=True,
        )
    )


async def _step(rig: LiveRig, index: int, prints: dict[int, list[tuple[D, Side, str]]]) -> None:
    """Prints of candle `index` arrive after the previous poll; then the poll of candle `index`."""
    for price, taker, qty in prints.get(index, []):
        await rig.futures.service.handle(
            print_trade(closed_at(index - 1) + 1, str(price), qty, taker)
        )
    await _book(rig, closed_at(index) - 1_000)
    rig.clock.now = closed_at(index)
    await rig.control.poll_all()


async def test_live_neutral_grid_matches_its_backtest(tmp_path: Path) -> None:
    rig = await _rig(tmp_path, GRID_ROWS)
    try:
        view = await _start(rig, leverage=1)
        run_id = view.record.config.run_id
        account = rig.futures.service.account(run_id)
        for index in range(FIRST, FIRST + 4):
            await _step(rig, index, GRID_PRINTS)

        live_fills = [(str(f.side), float(f.price), float(f.qty)) for f in account.fills()]
        live_open = sorted(
            (str(o.side), float(o.price or 0), float(o.orig_qty), bool(o.reduce_only))
            for o in account.open_orders(SYMBOL)
        )
        assert float(account.net_size(SYMBOL)) == 0.0
        assert live_fills == [("BUY", 100.0, 4.0), ("SELL", 150.0, 4.0)]
        assert live_open == [("BUY", 100.0, 4.0, False), ("SELL", 200.0, 3.0, False)]

        backtest, _ = await run_futures_bot(
            base_params(), path(list(GRID_ROWS.values())), quote=D("1800")
        )
        assert live_fills == futures_fills(backtest)
        assert live_open == sorted(futures_open(backtest))

        numbers = futures_grid_numbers(
            account.fills(),
            final_equity=view.current_value or D("0"),
            initial=D("1800"),
            started=view.record.config.created,
            ended=rig.clock.now,
            liquidation_price=None,
        )
        assert numbers.grid_profit == D("200")
    finally:
        await rig.close()


async def test_a_live_liquidation_stops_the_bot(tmp_path: Path) -> None:
    rig = await _rig(tmp_path, CRASH_ROWS)
    try:
        view = await _start(rig, leverage=20)
        run_id = view.record.config.run_id
        await _step(rig, FIRST, {})
        await _step(rig, FIRST + 1, CRASH_PRINTS)
        account = rig.futures.service.account(run_id)
        assert len(account.fills()) == 1

        # The mark stream reports 95 before the poll of candle 602: the leg is liquidated there.
        rig.futures.service.on_mark(
            MarkUpdate(SYMBOL, CRASH_MARK, D("0"), closed_at(FIRST + 2) - 500)
        )
        await _step(rig, FIRST + 2, {})

        settled = await rig.control.view(run_id)
        assert settled.record.state.status == "stopped"
        assert settled.record.state.stop_reason == "liquidation"
        assert len(account.liquidations) == 1
        assert account.positions() == []
        assert account.open_orders(SYMBOL) == []
    finally:
        await rig.close()
