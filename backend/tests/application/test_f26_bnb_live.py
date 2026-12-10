"""F26 BNB fees on live spot fills: the BNBUSDT price comes from the ticker port. Every number is
worked by hand. A buy of 0.1 BTC @50,000 is a notional of 5,000: the fee is 5 USDT, or 3.75 USDT
with the BNB discount, which at BNBUSDT 500 is 0.0075 BNB. Without BNB it is 0.0001 BTC."""

import asyncio
from decimal import Decimal

from application.f25_match_support import Clock, ScriptedStream
from application.paper_support import SYMBOLS
from papertrading.application.live_matching import LiveMatchingService
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import Fill, OrderRequest, OrderType, Side

D = Decimal
NOW = 1_800_000_000_000


def service_with(price_source: object) -> tuple[LiveMatchingService, Account]:
    wallet = Wallet({"USDT": D("10000"), "BTC": D("0"), "BNB": D("1")})
    account = Account(wallet, SYMBOLS, FeeSchedule(use_bnb=True), owner_id="test")
    service = LiveMatchingService(
        ScriptedStream(),
        account,
        SYMBOLS,
        clock=Clock(NOW),
        bnb_price=price_source,  # type: ignore[arg-type]
    )
    return service, account


def buy_fill(account: Account) -> Fill:
    request = OrderRequest(
        symbol="BTCUSDT", side=Side.BUY, type=OrderType.MARKET, quantity=D("0.1")
    )
    order = account.place(request, D("50000"), NOW)
    return account.apply_fill(order.order_id, D("50000"), D("0.1"), False, NOW)


def test_the_live_fee_is_paid_in_bnb_at_the_price_read_from_the_ticker_port() -> None:
    # The ticker says BNBUSDT 500: 3.75 / 500 = 0.0075 BNB.
    async def bnbusdt() -> Decimal:
        return D("500")

    service, account = service_with(bnbusdt)
    asyncio.run(service.refresh_bnb_price())
    fill = buy_fill(account)
    assert (fill.commission, fill.commission_asset) == (D("0.0075"), "BNB")


def test_a_failed_ticker_read_falls_back_to_the_received_asset() -> None:
    # The ticker is down, so no BNB price is known: the fee is 0.1 x 0.001 = 0.0001 BTC.
    async def down() -> Decimal:
        raise ConnectionError("the ticker is down")

    service, account = service_with(down)
    asyncio.run(service.refresh_bnb_price())
    fill = buy_fill(account)
    assert (fill.commission, fill.commission_asset) == (D("0.0001"), "BTC")
