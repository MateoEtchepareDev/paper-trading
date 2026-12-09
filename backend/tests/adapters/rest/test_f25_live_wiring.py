"""F25 B1/B2 wiring: the live futures service started by the app's lifespan. A restart with a
position open recovers the funding once; a later start charges nothing more."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from application.f25_live_support import HOUR, OWNER, SYMBOL, T0, live, open_db, trade
from application.f25_match_support import ScriptedHistory, ScriptedStream
from application.f25_support import SYMBOLS, TABLE_A, book
from fastapi.testclient import TestClient
from rest_support import BASE_URL, make_services

from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_matching import FuturesLive
from papertrading.domain.exchange.brackets import BracketBook
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallets
from papertrading.domain.models import Side
from papertrading.main import create_app

D = Decimal
EIGHT = 8 * HOUR


async def _symbols() -> dict[str, SymbolInfo]:
    return dict(SYMBOLS)


def _futures_on(path: Path, now: int, history: ScriptedHistory) -> FuturesLive:
    brackets: BracketBook = book(TABLE_A)
    return FuturesLive(
        SqliteFuturesJournal(open_db(path)),
        _symbols,
        lambda: brackets,
        ScriptedStream,
        FakeMarkStream([]),
        history,
        Wallets(),
        lambda: now,
    )


def test_the_lifespan_recovers_the_funding_once_across_restarts(tmp_path: Path) -> None:
    # A long 0.1 bought at 50,000 at 01:00, 10x isolated, fee 0.1%: margin 500, fee 5.00.
    # The app restarts at 09:00. The funding at 08:00 (rate 0.0001, mark 50,000) is charged once:
    #   0.1 x 50,000 x 0.0001 = 0.50 out of the isolated margin: locked 499.50, free 9,495.
    # The next restart at 10:00 finds no funding time left to charge.
    path = tmp_path / "db.sqlite"
    seed = live(open_db(path))
    seed.deposit(OWNER, D("10000"), T0)
    seed.set_leverage(OWNER, SYMBOL, 10, T0 + HOUR)
    trade(seed, Side.BUY, "0.1", "50000", T0 + HOUR)

    history = ScriptedHistory({T0 + EIGHT: "0.0001"}, {T0 + EIGHT: "50000"})
    first = _futures_on(path, T0 + 9 * HOUR, history)
    services = replace(make_services(path), futures=first)
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        assert client.get("/health").status_code == 200
        assert first.started
    assert history.calls == 2
    account = first.service.account(OWNER)
    assert account.wallet.balance("USDT").free == D("9495")
    assert account.wallet.balance("USDT").locked == D("499.5")

    later = ScriptedHistory({T0 + EIGHT: "0.0001"}, {T0 + EIGHT: "50000"})
    second = _futures_on(path, T0 + 10 * HOUR, later)
    services = replace(make_services(path), futures=second)
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        assert client.get("/health").status_code == 200
    assert later.calls == 0
    assert second.service.account(OWNER).wallet.balance("USDT").free == D("9495")
