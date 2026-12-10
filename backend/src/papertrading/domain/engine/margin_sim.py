"""F28 phase A in backtests: the spot margin account beside the spot engine. The wallet holds the
margin collateral. Each candle accrues interest to its time and checks the level at its low; a
strategy order borrows the asset its wallet lacks. The rules are in domain/exchange/margin.py,
the same ones the live margin account uses."""

from dataclasses import replace
from decimal import Decimal

from papertrading.domain.exchange.account import lock_for
from papertrading.domain.exchange.margin import (
    KIND_BORROW,
    QUOTE,
    Liquidation,
    MarginAccount,
    MarginCommand,
    MarginTerms,
    apply_command,
    candle_step,
)
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import Candle, OrderRequest

_ZERO = Decimal("0")


class MarginSim:
    def __init__(self, terms: MarginTerms, base: str) -> None:
        self.base = base
        self.account = MarginAccount(terms)
        self.liquidations = 0

    def _synced(self, wallet: Wallet) -> MarginAccount:
        held = {b.asset: b.total for b in wallet.balances() if b.total > _ZERO}
        return replace(self.account, collateral=held)

    def step(self, candle: Candle, wallet: Wallet) -> Liquidation | None:
        """Accrue to the candle's time and check the level at its low. A liquidation clears the
        loans and the collateral; the caller then cancels the open orders and calls settle."""
        outcome = candle_step(self._synced(wallet), self.base, candle.t, Decimal(str(candle.l)))
        self.account = outcome.account
        if outcome.liquidation is not None:
            self.liquidations += 1
        return outcome.liquidation

    def settle(self, wallet: Wallet, liquidation: Liquidation) -> None:
        """Sell every held asset and keep the USDT the liquidation returns."""
        for balance in wallet.balances():
            if balance.free > _ZERO:
                wallet.debit_free(balance.asset, balance.free)
        if liquidation.returned > _ZERO:
            wallet.credit(QUOTE, liquidation.returned)

    def fund(
        self, req: OrderRequest, ref: Decimal, now: int, wallet: Wallet, info: SymbolInfo
    ) -> None:
        """Borrow what the order's spot lock needs and the wallet lacks: quote for a buy, base for
        a sell. The lock carries the matcher's buffer, so the surplus stays as free collateral."""
        asset, amount = lock_for(req, info, ref)
        shortfall = amount - wallet.balance(asset).free
        if shortfall <= _ZERO:
            return
        cmd = MarginCommand(KIND_BORROW, now, asset, shortfall, {self.base: ref})
        self.account = apply_command(self._synced(wallet), cmd).account
        wallet.credit(asset, shortfall)

    def equity(self, close: Decimal, wallet: Wallet) -> Decimal:
        """The assets at the close, less the debt with its interest: the owner's equity."""
        acc = self._synced(wallet)
        prices = {self.base: close}
        return acc.assets_value(prices) - acc.debt_value(prices)
