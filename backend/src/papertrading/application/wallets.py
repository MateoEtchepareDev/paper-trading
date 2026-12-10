"""Wallets: balances, transfers between spot and futures, the ledger, and the person-only
top-up and reset (U19). The routes call top_up and reset only behind the admin token."""

from collections.abc import Mapping
from decimal import Decimal

from papertrading.application.futures_matching import FuturesLive
from papertrading.application.margin import CROSS, MarginService
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import LedgerRow
from papertrading.domain.errors import insufficient_balance_error, shape_error
from papertrading.domain.exchange.wallet import WalletKind
from papertrading.domain.models import Balance

FUTURES_OWNER = "manual"


class WalletService:
    def __init__(
        self,
        book: PaperBook,
        futures: FuturesLive | None = None,
        margin: MarginService | None = None,
    ) -> None:
        self._book = book
        self._futures = futures
        self._margin = margin

    async def balances(self, kind: WalletKind) -> list[Balance]:
        await self._book.ensure_started()
        if kind is WalletKind.MARGIN:
            return await self._margin_service().balances(CROSS)
        wallet = self._book.wallets.spot if kind is WalletKind.SPOT else self._book.wallets.futures
        return wallet.balances()

    def _margin_service(self) -> MarginService:
        if self._margin is None:
            raise shape_error("wallet", "the margin account is not available in this build")
        return self._margin

    async def sub_wallets(self) -> list[tuple[str, list[Balance]]]:
        """Each reservation (live run) with its balances, in the order they were made."""
        await self._book.ensure_started()
        return [(owner, sub.balances()) for owner, sub in self._book.wallets.sub_wallets().items()]

    async def transfer(
        self, asset: str, amount: Decimal, from_: WalletKind, to: WalletKind
    ) -> None:
        await self._book.ensure_started()
        if WalletKind.MARGIN in (from_, to):
            if {from_, to} != {WalletKind.SPOT, WalletKind.MARGIN}:
                raise shape_error("to", "the margin wallet moves only with the spot wallet")
            await self._margin_service().transfer(CROSS, asset, amount, to is WalletKind.MARGIN)
            return
        if from_ is WalletKind.FUTURES and self._futures is not None and self._futures.started:
            self._pull_manual_free(asset, amount)
        wallets = self._book.wallets
        self._book.write("transfer", lambda: wallets.transfer(asset, amount, from_, to))

    def _pull_manual_free(self, asset: str, amount: Decimal) -> None:
        """Before a futures-to-spot transfer, move the manual futures account's free cash back to
        the futures wallet. The transfer may take at most the available cash: the futures wallet's
        free plus the account's free. Locked margin and unrealised P&L are never available."""
        assert self._futures is not None
        service = self._futures.service
        account_free = service.account(FUTURES_OWNER).wallet.balance(asset).free
        wallet_free = self._book.wallets.futures.balance(asset).free
        available = account_free + wallet_free
        if amount > available:
            raise insufficient_balance_error(asset, amount, available)
        service.return_free(FUTURES_OWNER)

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
