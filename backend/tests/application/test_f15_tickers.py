"""F15 market view: the 24h ticker (cached 2 s), the top 20 USDT markets (cached 60 s), and the
last 5 public trades: from the stream when it delivered any, else from REST."""

from decimal import Decimal
from pathlib import Path

from application.paper_support import Clock, FakeTickerSource, book_event, make_book, trade
from papertrading.application.ports import Ticker
from papertrading.application.tickers import TickerService
from papertrading.application.trading import Trading

D = Decimal


def ticker(symbol: str, volume: str, last: str = "100") -> Ticker:
    return Ticker(symbol, D(last), D("1.25"), D("101"), D("98"), D(volume))


async def test_the_ticker_is_cached_for_two_seconds() -> None:
    clock = Clock(1000)
    source = FakeTickerSource([ticker("BTCUSDT", "5")], [])
    service = TickerService(source, clock)
    assert (await service.ticker("BTCUSDT")).last == D("100")
    clock.now = 2999
    await service.ticker("BTCUSDT")
    assert source.ticker_calls == 1
    clock.now = 3000
    await service.ticker("BTCUSDT")
    assert source.ticker_calls == 2


async def test_the_top_list_is_twenty_usdt_markets_by_quote_volume_cached_a_minute() -> None:
    clock = Clock(1000)
    rows = [ticker(f"C{i:02d}USDT", str(i)) for i in range(25)]
    source = FakeTickerSource(rows, [])
    service = TickerService(source, clock)
    top = await service.top()
    assert len(top) == 20
    assert [t.symbol for t in top[:3]] == ["C24USDT", "C23USDT", "C22USDT"]
    clock.now = 60_999
    await service.top()
    assert source.top_calls == 1
    clock.now = 61_000
    await service.top()
    assert source.top_calls == 2


async def test_market_shows_rest_trades_when_the_stream_delivered_none(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, _, _ = make_book(tmp_path / "paper.sqlite", clock)
    await book.ensure_started()
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    rest = [trade(900, "98", "0.1", tid="r1")]
    source = FakeTickerSource([ticker("BTCUSDT", "5")], rest)
    view = await Trading(book, TickerService(source, clock)).market("BTCUSDT")
    assert view.ticker is not None and view.ticker.change_pct == D("1.25")
    assert view.trades == tuple(rest)
    assert source.trade_calls == 1
    await book.close()


async def test_market_shows_the_last_five_streamed_trades_without_rest(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, _, _ = make_book(tmp_path / "paper.sqlite", clock)
    await book.ensure_started()
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    for i in range(6):
        await book.live.handle(trade(1000 + i, str(100 + i), "0.1", tid=f"s{i}"))
    source = FakeTickerSource([ticker("BTCUSDT", "5")], [trade(900, "1", "1", tid="r")])
    view = await Trading(book, TickerService(source, clock)).market("BTCUSDT")
    assert [t.trade_id for t in view.trades] == ["s1", "s2", "s3", "s4", "s5"]
    assert source.trade_calls == 0
    await book.close()


async def test_top_markets_is_empty_without_a_ticker_source(tmp_path: Path) -> None:
    book, _, _ = make_book(tmp_path / "paper.sqlite", Clock(1000))
    assert await Trading(book).top_markets() == []
    await book.close()
