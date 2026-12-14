"""R-F5 (found 2026-12-14 in scalping research): live futures paper orders were matched on the
Binance spot book and charged spot fees. A 0.002 BTC market buy filled at the spot ask
47,326.21 while the futures ask was 47,307.60, and paid 0.1% instead of 0.05%. The app now
feeds live futures from the USDⓈ-M stream and charges USDⓈ-M VIP 0 fees."""

import asyncio
from decimal import Decimal
from pathlib import Path

from application.f25_live_support import OWNER, SYMBOL, T0, open_db
from application.f25_support import SYMBOLS, TABLE_A, book

from papertrading.adapters.outbound.market_data.ccxt_stream import usdm_stream
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_live import LiveFutures
from papertrading.domain.exchange.fees import USDM_FEES
from papertrading.domain.exchange.futures_account import FuturesAccount
from papertrading.domain.models import OrderRequest, OrderType, Side

D = Decimal


def test_the_live_futures_stream_uses_the_usdm_exchange_client() -> None:
    stream = usdm_stream()
    client = stream._factory()  # pyright: ignore[reportPrivateUsage]
    try:
        assert client.id == "binanceusdm"
    finally:
        asyncio.run(client.close())


def test_usdm_fees_are_binance_vip0_futures_rates() -> None:
    assert USDM_FEES.maker == D("0.0002")
    assert USDM_FEES.taker == D("0.0005")
    assert USDM_FEES.use_bnb is False


def test_a_taker_fill_with_usdm_fees_pays_five_basis_points(tmp_path: Path) -> None:
    # 0.002 BTC bought at 47,307.60 as a taker: notional 94.6152, fee 0.05% = 0.0473076.
    def new_account() -> FuturesAccount:
        return FuturesAccount(SYMBOLS, book(TABLE_A), USDM_FEES, "USDT", D(0))

    futures = LiveFutures(SqliteFuturesJournal(open_db(tmp_path / "db.sqlite")), new_account)
    futures.deposit(OWNER, D("100"), T0)
    req = OrderRequest(symbol=SYMBOL, side=Side.BUY, type=OrderType.MARKET, quantity=D("0.002"))
    order = futures.place(OWNER, req, D("47307.60"), T0)
    futures.fill(OWNER, order.order_id, D("47307.60"), D("0.002"), False, T0)
    fees = [row for row in futures.account(OWNER).ledger() if row.kind == "fee"]
    assert sum((row.amount for row in fees), D(0)) == D("-0.0473076")
