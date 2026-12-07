"""Wallets: balances, the ledger and transfers (any user). Top-up and reset need the admin token."""

from decimal import Decimal

from fastapi import APIRouter, Depends, Query

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.paper import (
    ledger_out,
    paper_trading,
    parse_decimal,
)
from papertrading.adapters.inbound.rest.schemas import (
    AmountIn,
    BalanceOut,
    LedgerOut,
    ResetIn,
    TransferIn,
)
from papertrading.adapters.inbound.rest.security import require_admin
from papertrading.application.parsing import parse_member
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.errors import fmt_decimal, shape_error
from papertrading.domain.exchange.wallet import WalletKind

router = APIRouter()


def _balances(trading: Trading, rows: list[tuple[str, Decimal, Decimal]]) -> list[BalanceOut]:
    out: list[BalanceOut] = []
    for asset, free, locked in rows:
        price = trading.value_price(asset)
        value = None if price is None else fmt_decimal((free + locked) * price)
        out.append(
            BalanceOut(
                asset=asset,
                free=fmt_decimal(free),
                locked=fmt_decimal(locked),
                value_usdt=value,
            )
        )
    return out


async def _wallet_rows(
    wallets: WalletService, kind: WalletKind
) -> list[tuple[str, Decimal, Decimal]]:
    return [(b.asset, b.free, b.locked) for b in await wallets.balances(kind)]


def _positive(name: str, value: str) -> Decimal:
    amount = parse_decimal(name, value)
    if amount is None or amount <= 0:
        raise shape_error(name, f"{name} must be greater than 0")
    return amount


@router.get("/wallet", response_model=list[BalanceOut], summary="Balances of a wallet")
async def get_wallet(api: ApiDep, wallet: str = "spot") -> list[BalanceOut]:
    trading, wallets = paper_trading(api)
    kind = parse_member(WalletKind, "wallet", wallet)
    return _balances(trading, await _wallet_rows(wallets, kind))


@router.get("/wallet/ledger", response_model=list[LedgerOut], summary="Ledger, newest first")
async def get_ledger(
    api: ApiDep,
    wallet: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[LedgerOut]:
    _, wallets = paper_trading(api)
    kind = None if wallet is None else parse_member(WalletKind, "wallet", wallet)
    return [ledger_out(r) for r in await wallets.ledger(kind, limit, offset)]


@router.post(
    "/wallet/transfer",
    response_model=dict[str, list[BalanceOut]],
    summary="Move free funds between spot and futures",
)
async def transfer(api: ApiDep, body: TransferIn) -> dict[str, list[BalanceOut]]:
    trading, wallets = paper_trading(api)
    source = parse_member(WalletKind, "from", body.from_wallet)
    target = parse_member(WalletKind, "to", body.to)
    await wallets.transfer(body.asset.upper(), _positive("amount", body.amount), source, target)
    return {
        str(kind): _balances(trading, await _wallet_rows(wallets, kind))
        for kind in (WalletKind.SPOT, WalletKind.FUTURES)
    }


@router.post(
    "/wallet/top-up",
    response_model=list[BalanceOut],
    dependencies=[Depends(require_admin)],
    summary="Add virtual funds to the spot wallet (admin)",
)
async def top_up(api: ApiDep, body: AmountIn) -> list[BalanceOut]:
    trading, wallets = paper_trading(api)
    await wallets.top_up(body.asset.upper(), _positive("amount", body.amount))
    return _balances(trading, await _wallet_rows(wallets, WalletKind.SPOT))


@router.post(
    "/wallet/reset",
    response_model=list[BalanceOut],
    dependencies=[Depends(require_admin)],
    summary="Cancel all open orders and set the spot balances (admin)",
)
async def reset(api: ApiDep, body: ResetIn) -> list[BalanceOut]:
    trading, wallets = paper_trading(api)
    balances = {k.upper(): _nonnegative(k, v) for k, v in body.balances.items()}
    await wallets.reset(balances)
    return _balances(trading, await _wallet_rows(wallets, WalletKind.SPOT))


def _nonnegative(asset: str, value: str) -> Decimal:
    amount = parse_decimal(asset, value)
    if amount is None or amount < 0:
        raise shape_error(asset, f"balance of {asset} must not be negative")
    return amount
