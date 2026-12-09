"""F25 B2: a live futures run takes its quote cash from the futures wallet and gives it back on
release; a restart recovers the funding once. Every number is worked by hand in the comments."""

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest

from application.f25_match_support import (
    HOUR,
    OWNER,
    SYMBOL,
    T0,
    Rig,
    ScriptedHistory,
    feed_book,
)
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.wallet import WalletKind
from papertrading.domain.live.events import EventKind
from papertrading.domain.models import OrderRequest, OrderType, Side

D = Decimal


def market(side: Side, qty: str) -> OrderRequest:
    return OrderRequest(symbol=SYMBOL, side=side, type=OrderType.MARKET, quantity=D(qty))


def test_a_run_reserves_from_the_futures_wallet_and_returns_it_on_release(tmp_path: Path) -> None:
    # Spot 3,000 USDT moves to the futures wallet. 2,000 of it funds the owner at 10x.
    # Buy 0.02 at 50,000: notional 1,000, margin 100, fee 0.1% = 1.00; free 2,000 - 101 = 1,899.
    # Sell 0.02 at 50,000: margin 100 back, fee 1.00; free 1,899 + 100 - 1 = 1,998.
    # Release with no position: 1,998 goes back. Futures wallet = 1,000 + 1,998 = 2,998, and
    # spot 0. The 2 USDT is the two fees.
    rig = Rig(tmp_path / "f.db")
    rig.wallets.spot.credit("USDT", D("3000"))
    rig.wallets.transfer("USDT", D("3000"), WalletKind.SPOT, WalletKind.FUTURES)
    rig.futures.set_leverage(OWNER, SYMBOL, 10, T0)

    async def scenario() -> None:
        rig.service.attach(OWNER)
        await feed_book(rig, T0 + 1, [("50000", "1")], [("50000", "1")])
        rig.service.fund(OWNER, D("2000"))
        assert rig.wallets.futures.balance("USDT").free == D("1000")
        await rig.service.place(OWNER, market(Side.BUY, "0.02"))
        with pytest.raises(DomainError):
            rig.service.release(OWNER)
        await rig.service.place(OWNER, market(Side.SELL, "0.02"))
        assert rig.service.release(OWNER) == D("1998")

    asyncio.run(scenario())
    assert rig.wallets.spot.balance("USDT").total == D("0")
    assert rig.wallets.futures.balance("USDT").free == D("2998")
    assert rig.futures.account(OWNER).wallet.balance("USDT").total == D("0")
    rig.db.close()


def test_a_run_cannot_take_more_than_the_futures_wallet_holds(tmp_path: Path) -> None:
    # The futures wallet holds 1,000. Funding 1,500 is refused and nothing moves.
    rig = Rig(tmp_path / "r.db")
    rig.wallets.spot.credit("USDT", D("1000"))
    rig.wallets.transfer("USDT", D("1000"), WalletKind.SPOT, WalletKind.FUTURES)
    with pytest.raises(DomainError):
        rig.service.fund(OWNER, D("1500"))
    assert rig.wallets.futures.balance("USDT").free == D("1000")
    assert rig.futures.deposits(OWNER) == D("0")
    rig.db.close()


def test_recovery_after_a_restart_charges_the_funding_once(tmp_path: Path) -> None:
    # A long 0.1 bought at 50,000 at 01:00 (10x isolated, fee 0.1%): margin 500, fee 5.00.
    # Restart at 09:00. The funding time 08:00 passed with rate 0.0001 and mark 50,000:
    #   funding = 0.1 x 50,000 x 0.0001 = 0.50 paid by the long. On an isolated position it comes
    #   out of the position's margin: locked 500 - 0.50 = 499.50; free 10,000 - 500 - 5 = 9,495.
    # A second recover() charges nothing and reads the history no more.
    path = tmp_path / "rc.db"
    first = Rig(path, now=T0 + HOUR)
    first.futures.deposit(OWNER, D("10000"), T0)
    first.futures.set_leverage(OWNER, SYMBOL, 10, T0)

    async def before_restart() -> None:
        first.service.attach(OWNER)
        await feed_book(first, T0 + HOUR, [("49990", "1")], [("50000", "1")])
        await first.service.place(OWNER, market(Side.BUY, "0.1"))

    asyncio.run(before_restart())
    first.db.close()

    history = ScriptedHistory({T0 + 8 * HOUR: "0.0001"}, {T0 + 8 * HOUR: "50000"})
    second = Rig(path, now=T0 + 9 * HOUR, history=history)

    async def after_restart() -> tuple[list[str], list[str]]:
        first_kinds = [d.kind for d in await second.service.recover()]
        second_kinds = [d.kind for d in await second.service.recover()]
        return first_kinds, second_kinds

    first_kinds, second_kinds = asyncio.run(after_restart())
    account = second.futures.account(OWNER)
    assert first_kinds == [EventKind.FUNDING.value]
    assert second_kinds == []
    assert account.wallet.balance("USDT").free == D("9495")
    assert account.wallet.balance("USDT").locked == D("499.5")
    assert account.positions(SYMBOL)[0].size == D("0.1")
    assert history.calls == 2
    second.db.close()
