"""Wallets: balances, transfers between spot and futures, the ledger, and the person-only
top-up and reset (U19). The routes call top_up and reset only behind the admin token."""

from collections.abc import Mapping
from decimal import Decimal

from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import LedgerRow
from papertrading.domain.exchange.wallet import WalletKind
from papertrading.domain.models import Balance


class WalletService:
    def __init__(self, book: PaperBook) -> None:
        self._book = book

    async def balances(self, kind: WalletKind) -> list[Balance]:
        await self._book.ensure_started()
        wallet = self._book.wallets.spot if kind is WalletKind.SPOT else self._book.wallets.futures
        return wallet.balances()

    async def sub_wallets(self) -> list[tuple[str, list[Balance]]]:
        """Each reservation (live run) with its balances, in the order they were made."""
        await self._book.ensure_started()
        return [(owner, sub.balances()) for owner, sub in self._book.wallets.sub_wallets().items()]

    async def transfer(
        self, asset: str, amount: Decimal, from_: WalletKind, to: WalletKind
    ) -> None:
        await self._book.ensure_started()
        wallets = self._book.wallets
        self._book.write("transfer", lambda: wallets.transfer(asset, amount, from_, to))

    async def top_up(self, asset: str, amount: Decimal) -> None:
        await self._book.ensure_started()
        wallets = self._book.wallets
        self._book.write("top_up", lambda: wallets.top_up(asset, amount))

    async def reset(self, balances: Mapping[str, Decimal]) -> None:
        """Cancel every open paper order, then set the spot balances and clear futures."""
        await self._book.ensure_started()
        live = self._book.live
        for order in self._book.account.open_orders():
            await live.cancel(order.order_id)
        wallets = self._book.wallets
        self._book.write("reset", lambda: wallets.reset(dict(balances)))

    async def ledger(self, wallet: WalletKind | None, limit: int, offset: int) -> list[LedgerRow]:
        await self._book.ensure_started()
        return self._book.ledger(None if wallet is None else str(wallet), limit, offset)
