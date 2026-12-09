"""F25 phase B: a live run (a sandbox strategy) on USDT-margined futures. The run is funded
from the futures wallet, its order intents go to its futures account (shorts and reduce-only
included), and its ctx.position is the signed size of its futures account. Stopping with close
closes the leg and gives the free quote back to the futures wallet.

Hand numbers: quote 1,000 from the futures wallet; leverage 5x; the book and the mark are 100.
- candle 600: sell 50 short. Notional 5,000, margin 5,000 / 5 = 1,000, which is the whole quote.
- candle 601: the strategy sees position -50. It buys 20 reduce-only. Realised 0 (100 in, 100
  out). The margin of the 20 closed is 1,000 x 20 / 50 = 400, so 400 is free and 600 is locked.
- candle 602: the position is -30 (ctx.position) and the free quote is 400.
- stop with close: buy the last 30 at 100, the margin 600 comes back, and the free 1,000 returns
  to the futures wallet (released = 1,000).
"""

from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from application.f25_match_support import NoHistory, ScriptedStream, levels
from application.f25_support import SYMBOLS, TABLE_A
from application.f25_support import book as bracket_book
from application.paper_support import ZERO_FEES
from application.test_f16_live import Harness, at, build, closed_at, request
from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_matching import FuturesLive
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.models import Candle

D = Decimal
SYMBOL = "BTCUSDT"
QUOTE = "USDT"
SHORT_AT = 600
REDUCE_AT = 601


async def _symbols() -> dict[str, object]:
    return dict(SYMBOLS)


def _futures(path: Path, h: Harness) -> FuturesLive:
    return FuturesLive(
        SqliteFuturesJournal(Database(path / "futures.sqlite")),
        _symbols,  # pyright: ignore[reportArgumentType]
        lambda: bracket_book(TABLE_A),
        ScriptedStream,
        FakeMarkStream([]),
        NoHistory(),
        h.paper.wallets,
        h.clock,
        fees=ZERO_FEES,
    )


async def _book(fut: FuturesLive, t: int) -> None:
    """Bids and asks of 1,000 at 100: a market order of up to 1,000 fills at 100."""
    bids = levels([("100", "1000")])
    asks = levels([("100", "1000")])
    await fut.service.handle(OrderBook(SYMBOL, t, bids, asks))


def _script(seen: dict[int, tuple[Decimal, Decimal]]) -> object:
    def script(candle: Candle, view: PortfolioView) -> Sequence[dict[str, object]]:
        seen[candle.t] = (view.base_total, view.quote_free)
        if candle.t == at(SHORT_AT):
            return [{"symbol": SYMBOL, "side": "SELL", "type": "MARKET", "quantity": "50"}]
        if candle.t == at(REDUCE_AT):
            return [
                {
                    "symbol": SYMBOL,
                    "side": "BUY",
                    "type": "MARKET",
                    "quantity": "20",
                    "reduce_only": True,
                }
            ]
        return []

    return script


async def test_short_then_reduce_only_on_a_futures_run(tmp_path: Path) -> None:
    seen: dict[int, tuple[Decimal, Decimal]] = {}
    h = await build(tmp_path, _script(seen))  # pyright: ignore[reportArgumentType]
    fut = _futures(tmp_path, h)
    await fut.start()
    h.control.attach_futures(fut)
    h.paper.wallets.futures.credit(QUOTE, D("1000"))
    try:
        view = await h.control.start(request(symbol=SYMBOL, quote=D("1000"), market="futures"))
        run_id = view.record.config.run_id
        assert h.paper.wallets.futures.balance(QUOTE).free == D("0")
        fut.service.set_leverage(run_id, SYMBOL, 5)
        account = fut.service.account(run_id)

        for index in (SHORT_AT, REDUCE_AT, REDUCE_AT + 1):
            await _book(fut, closed_at(index))
            await h.tick(index)

        # The strategy sees a short of 50 at candle 601, and 30 at candle 602, with 400 free.
        assert seen[at(REDUCE_AT)][0] == D("-50")
        assert seen[at(REDUCE_AT + 1)] == (D("-30"), D("400"))
        [leg] = account.positions()
        assert (leg.size, leg.entry_price) == (D("-30"), D("100"))
        assert account.wallet.balance(QUOTE).free == D("400")
        assert account.wallet.balance(QUOTE).locked == D("600")

        # Stop with close: the last 30 are bought back at 100 and the free 1,000 returns.
        h.clock.now = closed_at(REDUCE_AT + 1) + 1_000
        await _book(fut, h.clock.now)
        result = await h.control.stop(run_id, close=True)
        assert result.released == {QUOTE: D("1000")}
        assert account.positions() == []
        assert h.paper.wallets.futures.balance(QUOTE).free == D("1000")
    finally:
        await fut.close()
        await h.close()
