"""F19 REST: 24h tickers, recent trades, candles and the BNB fee setting (AC1). Candles never reach
the backtest store; bad symbols, timeframes and limits give codes with hints; the fee setting is
person-only and survives a restart."""

import asyncio
import dataclasses
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from application.paper_support import (
    Clock,
    FakeTickerSource,
    book_event,
    make_book,
)
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.settings_store import SqliteSettingsStore
from papertrading.application.fee_settings import FeeSettings, load_use_bnb
from papertrading.application.ports import Ticker
from papertrading.application.tickers import TickerService
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.exchange.book import PublicTrade
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.models import Candle, Side
from papertrading.main import create_app
from papertrading.services import Services

AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}
D = Decimal


def _ticker(symbol: str, volume: str) -> Ticker:
    return Ticker(
        symbol=symbol,
        last=D("100"),
        change_pct=D("1.5"),
        high=D("110"),
        low=D("90"),
        quote_volume=D(volume),
    )


class FakeCandles:
    def __init__(self) -> None:
        self.calls = 0

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        self.calls += 1
        step = 3_600_000
        return [Candle(t=t, o=1.5, h=2.0, l=1.0, c=1.75, v=3.0) for t in range(start, end, step)]


@dataclasses.dataclass
class Rig:
    client: TestClient
    services: Services
    clock: Clock
    tickers: FakeTickerSource
    candles: FakeCandles


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    base = make_services(tmp_path / "db.sqlite")
    book, _, _ = make_book(tmp_path / "paper.sqlite", Clock(1000), fees={"BTCUSDT": FeeSchedule()})
    asyncio.run(book.ensure_started())
    asyncio.run(book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")])))
    clock = Clock(10_000_000)
    tickers = FakeTickerSource(
        [_ticker("BTCUSDT", "10"), _ticker("ETHUSDT", "5"), _ticker("ETHBTC", "100")],
        [PublicTrade("BTCUSDT", 5, D("99"), D("0.5"), Side.BUY, "t1")],
    )
    candles = FakeCandles()
    fees = FeeSettings(SqliteSettingsStore(Database(tmp_path / "settings.sqlite")), book)
    services = dataclasses.replace(
        base,
        paper=book,
        trading=Trading(book, TickerService(tickers, clock, candles)),
        wallets=WalletService(book),
        fees=fees,
    )
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        yield Rig(client, services, clock, tickers, candles)


def test_tickers_filter_by_quote_and_search_and_sort_by_volume(rig: Rig) -> None:
    usdt = rig.client.get("/api/markets/tickers", params={"quote": "USDT"}).json()
    assert [row["symbol"] for row in usdt] == ["BTCUSDT", "ETHUSDT"]
    assert usdt[0] == {
        "symbol": "BTCUSDT",
        "last_price": "100",
        "change_pct": "1.5",
        "high": "110",
        "low": "90",
        "quote_volume": "10",
    }
    searched = rig.client.get("/api/markets/tickers", params={"search": "eth"}).json()
    assert [row["symbol"] for row in searched] == ["ETHUSDT"]
    btc = rig.client.get("/api/markets/tickers", params={"quote": "btc"}).json()
    assert [row["symbol"] for row in btc] == ["ETHBTC"]


def test_all_tickers_are_cached_for_ten_seconds(rig: Rig) -> None:
    rig.client.get("/api/markets/tickers")
    rig.client.get("/api/markets/tickers")
    assert rig.tickers.top_calls == 1
    rig.clock.now += 10_001
    rig.client.get("/api/markets/tickers")
    assert rig.tickers.top_calls == 2


def test_bad_ticker_arguments_give_codes_with_hints(rig: Rig) -> None:
    response = rig.client.get("/api/markets/tickers", params={"limit": 0})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "order_shape"
    assert error["hint"]


def test_recent_trades_return_strings_and_respect_the_limit(rig: Rig) -> None:
    rows = rig.client.get("/api/markets/BTCUSDT/trades", params={"limit": 1}).json()
    assert rows == [{"trade_id": "t1", "time": 5, "price": "99", "qty": "0.5", "taker_side": "BUY"}]


def test_an_unknown_symbol_gives_its_code(rig: Rig) -> None:
    response = rig.client.get("/api/markets/NOPEUSDT/trades")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unknown_symbol"


def test_candles_return_the_last_rows_as_strings(rig: Rig) -> None:
    rows = rig.client.get(
        "/api/markets/BTCUSDT/candles", params={"timeframe": "1h", "limit": 3}
    ).json()
    assert len(rows) == 3
    assert rows[0] == {
        "time": rows[0]["time"],
        "open": "1.5",
        "high": "2",
        "low": "1",
        "close": "1.75",
        "volume": "3",
    }


def test_a_bad_timeframe_or_limit_is_refused_with_a_hint(rig: Rig) -> None:
    bad_frame = rig.client.get("/api/markets/BTCUSDT/candles", params={"timeframe": "2m"})
    assert bad_frame.status_code == 400
    assert "1h" in bad_frame.json()["error"]["hint"]
    too_many = rig.client.get("/api/markets/BTCUSDT/candles", params={"limit": 1001})
    assert too_many.status_code == 400


def test_candles_are_cached_for_one_candle_length(rig: Rig) -> None:
    rig.client.get("/api/markets/BTCUSDT/candles", params={"timeframe": "1h", "limit": 2})
    rig.client.get("/api/markets/BTCUSDT/candles", params={"timeframe": "1h", "limit": 5})
    assert rig.candles.calls == 1
    rig.clock.now += 3_600_000
    rig.client.get("/api/markets/BTCUSDT/candles", params={"timeframe": "1h", "limit": 2})
    assert rig.candles.calls == 2


def test_settings_report_the_fee_setting_and_the_standard_rates(rig: Rig) -> None:
    fees = rig.client.get("/api/settings").json()["fees"]
    assert fees == {"use_bnb": False, "maker": "0.001", "taker": "0.001"}


def test_only_the_person_can_change_the_fee_setting(rig: Rig) -> None:
    refused = rig.client.put("/api/settings/fees", json={"use_bnb": True})
    assert refused.status_code == 401
    accepted = rig.client.put("/api/settings/fees", json={"use_bnb": True}, headers=AUTH)
    assert accepted.status_code == 200
    assert accepted.json()["fees"]["use_bnb"] is True
    assert rig.services.paper is not None
    assert rig.services.paper.fees["BTCUSDT"].use_bnb is True


def test_the_fee_setting_is_saved_for_the_next_start(tmp_path: Path) -> None:
    store = SqliteSettingsStore(Database(tmp_path / "settings.sqlite"))
    FeeSettings(store, make_book(tmp_path / "a.sqlite", Clock(1000))[0]).set_use_bnb(True)
    assert load_use_bnb(SqliteSettingsStore(Database(tmp_path / "settings.sqlite"))) is True


def test_a_bad_fee_body_is_refused(rig: Rig) -> None:
    response = rig.client.put("/api/settings/fees", json={"use_bnb": "maybe"}, headers=AUTH)
    assert response.status_code == 400


def test_the_price_of_a_ticker_is_a_decimal_string(rig: Rig) -> None:
    rows = rig.client.get("/api/markets/tickers").json()
    assert all(isinstance(row["last_price"], str) for row in rows)
    assert Decimal(rows[0]["last_price"]) == D("100")


def test_spot_plus_sub_wallets_equal_the_total_as_exact_strings(rig: Rig) -> None:
    paper = rig.services.paper
    assert paper is not None
    wallets = paper.wallets
    wallets.top_up("BTC", D("1.5"))
    wallets.reserve("run-1", {"BTC": D("0.125")})
    wallets.reserve("run-2", {"BTC": D("0.0001")})

    spot = {row["asset"]: row for row in rig.client.get("/api/wallet").json()}
    subs = rig.client.get("/api/wallet/sub-wallets").json()
    total = {row["asset"]: row for row in rig.client.get("/api/wallet/total").json()}

    assert [sub["owner"] for sub in subs] == ["live:run-1", "live:run-2"]
    assert [sub["run_id"] for sub in subs] == ["run-1", "run-2"]
    assert subs[0]["balances"][0]["free"] == "0.125"
    assert spot["BTC"]["free"] == "1.3749"
    assert total["BTC"]["free"] == "1.5"
    assert total["BTC"]["locked"] == "0"

    for asset, row in total.items():
        parts = [D(spot[asset]["free"]) if asset in spot else D(0)]
        for sub in subs:
            parts += [D(b["free"]) for b in sub["balances"] if b["asset"] == asset]
        assert sum(parts, D(0)) == D(row["free"]), asset
