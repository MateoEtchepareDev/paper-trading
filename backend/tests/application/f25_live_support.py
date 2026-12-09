"""F25 live futures test support: the phase A bracket table and symbols, a real journal on a
database file, order helpers, and the ledger reconciliation (wallet = deposits + ledger)."""

from decimal import Decimal
from pathlib import Path

from application.f25_support import SYMBOLS, TABLE_A, book
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_live import LiveFutures
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures_account import FuturesAccount
from papertrading.domain.models import Order, OrderRequest, OrderType, Side

HOUR = 3_600_000
EIGHT_HOURS = 8 * HOUR
# Aligned to a funding time (a multiple of 8 hours on the UTC clock).
T0 = 1_800_000_000_000 // EIGHT_HOURS * EIGHT_HOURS
SYMBOL = "BTCUSDT"
OWNER = "manual"


def new_account() -> FuturesAccount:
    return FuturesAccount(SYMBOLS, book(TABLE_A), FeeSchedule(), "USDT", Decimal("0"))


def open_db(path: Path) -> Database:
    return Database(path)


def live(db: Database) -> LiveFutures:
    return LiveFutures(SqliteFuturesJournal(db), new_account)


def market(side: Side, qty: str) -> OrderRequest:
    return OrderRequest(symbol=SYMBOL, side=side, type=OrderType.MARKET, quantity=Decimal(qty))


def trade(
    futures: LiveFutures, side: Side, qty: str, price: str, now: int, owner: str = OWNER
) -> Order:
    """A market order at `price`: place it, then fill it in full as a taker."""
    order = futures.place(owner, market(side, qty), Decimal(price), now)
    futures.fill(owner, order.order_id, Decimal(price), Decimal(qty), False, now)
    return order


def reconcile(futures: LiveFutures, owner: str = OWNER) -> None:
    """Every wallet movement is a deposit, a ledger row or bad debt the wallet does not pay. The
    check is to 1e-9: a liquidation price is a 28-digit Decimal, so the rounding is not exact."""
    account = futures.account(owner)
    total = account.wallet.balance("USDT").total
    rows = account.ledger()
    booked = sum((row.amount for row in rows if row.kind != "bad_debt"), Decimal(0))
    absorbed = -sum((row.amount for row in rows if row.kind == "bad_debt"), Decimal(0))
    assert abs(total - (futures.deposits(owner) + booked + absorbed)) < Decimal("1e-9")


def feed_kinds(db: Database) -> list[str]:
    return [str(row["kind"]) for row in db.query("SELECT kind FROM events ORDER BY id")]
