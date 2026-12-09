"""F25 B2: restart recovery of live futures. The journal rebuilds every account; a funding time
that passed while the app was down is charged once. Numbers are worked by hand in the comments."""

from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from application.f25_live_support import (
    EIGHT_HOURS,
    HOUR,
    OWNER,
    SYMBOL,
    T0,
    live,
    market,
    new_account,
    open_db,
    reconcile,
    trade,
)
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_live import JournalRow, LiveFutures
from papertrading.domain.errors import DomainError
from papertrading.domain.live.events import FeedDraft
from papertrading.domain.models import Side


def _snapshot(futures: LiveFutures, owner: str) -> tuple[object, ...]:
    account = futures.account(owner)
    balance = account.wallet.balance("USDT")
    return (
        account.positions(SYMBOL),
        balance.free,
        balance.locked,
        [(row.time, row.kind, row.amount) for row in account.ledger()],
        account.leverage(SYMBOL),
        account.margin_mode(SYMBOL),
        account.position_mode,
        futures.deposits(owner),
    )


def test_restart_mid_position_keeps_positions_margin_modes_and_order_ids(tmp_path: Path) -> None:
    # Manual: 10,000 USDT, 10x isolated, 1 BTC long at 50,000: margin 5,000, fee 50.
    #   free 4,950, locked 5,000. Bot: 500 USDT, nothing open.
    # After the restart the same state is read back. Selling 0.5 at 51,000 then gives:
    #   realised +500, margin released 2,500, fee 0.1% x 25,500 = 25.50.
    #   free 4,950 + 2,500 + 500 - 25.50 = 7,924.50, locked 2,500, total 10,424.50.
    path = tmp_path / "t.db"
    db = open_db(path)
    first = live(db)
    first.on_mark(SYMBOL, Decimal("50000"), Decimal("0.0001"), T0 + HOUR)
    first.deposit(OWNER, Decimal("10000"), T0)
    first.deposit("bot", Decimal("500"), T0)
    first.set_leverage(OWNER, SYMBOL, 10, T0 + HOUR)
    order = trade(first, Side.BUY, "1", "50000", T0 + HOUR)
    before = _snapshot(first, OWNER)
    db.close()

    db = open_db(path)
    second = live(db)
    assert second.owners() == ["bot", OWNER]
    assert _snapshot(second, OWNER) == before
    assert _snapshot(second, "bot")[1] == Decimal("500")
    next_order = second.place(OWNER, market(Side.BUY, "0.1"), Decimal("51000"), T0 + 2 * HOUR)
    assert next_order.order_id == order.order_id + 1
    second.cancel(OWNER, next_order.order_id, T0 + 2 * HOUR)

    trade(second, Side.SELL, "0.5", "51000", T0 + 2 * HOUR)
    balance = second.account(OWNER).wallet.balance("USDT")
    assert balance.free == Decimal("7924.5")
    assert balance.locked == Decimal("2500")
    assert balance.total == Decimal("10424.5")
    reconcile(second)
    db.close()


def test_funding_time_passed_while_down_is_charged_once(tmp_path: Path) -> None:
    # 10,000 USDT, 10x isolated long 1 BTC at 50,000: total 9,950 after the fee; locked 5,000.
    # The app is down at 08:00. On recovery the 08:00 funding is charged from the rate and mark
    #   in the history: 1 x 50,000 x 0.0001 = 5.00. Total 9,945.
    # Recovering again, at the same time or at 15:00, charges nothing more.
    # 16:00 passes while down too: 1 x 51,000 x 0.0002 = 10.20, charged once. Total 9,934.80.
    path = tmp_path / "t.db"
    db = open_db(path)
    first = live(db)
    first.on_mark(SYMBOL, Decimal("50000"), Decimal("0.0001"), T0 + HOUR)
    first.deposit(OWNER, Decimal("10000"), T0)
    first.set_leverage(OWNER, SYMBOL, 10, T0 + HOUR)
    trade(first, Side.BUY, "1", "50000", T0 + HOUR)
    db.close()

    def history(symbol: str, time: int) -> tuple[Decimal, Decimal]:
        if time < T0 + 2 * EIGHT_HOURS:
            return Decimal("0.0001"), Decimal("50000")
        return Decimal("0.0002"), Decimal("51000")

    for now, expected in [
        (T0 + EIGHT_HOURS + 60_000, Decimal("9945")),
        (T0 + EIGHT_HOURS + 60_000, Decimal("9945")),
        (T0 + 15 * HOUR, Decimal("9945")),
        (T0 + 2 * EIGHT_HOURS + 60_000, Decimal("9934.8")),
        (T0 + 2 * EIGHT_HOURS + 60_000, Decimal("9934.8")),
    ]:
        db = open_db(path)
        again = live(db)
        again.recover(now, history)
        assert again.account(OWNER).wallet.balance("USDT").total == expected
        reconcile(again)
        db.close()

    db = open_db(path)
    final = live(db)
    funding = [r.amount for r in final.account(OWNER).ledger() if r.kind == "funding"]
    assert funding == [Decimal("-5"), Decimal("-10.2")]
    db.close()


class _FailingJournal(SqliteFuturesJournal):
    """A journal whose first save fails, as a full disk would."""

    def __init__(self, db: Database) -> None:
        super().__init__(db)
        self.fail_next = True

    def commit(
        self,
        batches: Sequence[tuple[str, Sequence[JournalRow]]],
        drafts: Sequence[FeedDraft],
    ) -> None:
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("disk full")
        super().commit(batches, drafts)


def test_a_failed_save_leaves_memory_equal_to_the_journal(tmp_path: Path) -> None:
    # The first save fails: the deposit is not in memory, nor in the journal. A rejected order
    # (more margin than the wallet holds) writes nothing either.
    db = open_db(tmp_path / "t.db")
    futures = LiveFutures(_FailingJournal(db), new_account)
    with pytest.raises(RuntimeError):
        futures.deposit(OWNER, Decimal("1000"), T0)
    assert futures.account(OWNER).wallet.balance("USDT").total == Decimal("0")
    assert db.query("SELECT COUNT(*) AS n FROM futures_journal")[0]["n"] == 0

    futures.deposit(OWNER, Decimal("1000"), T0)
    futures.set_leverage(OWNER, SYMBOL, 10, T0)
    with pytest.raises(DomainError):
        futures.place(OWNER, market(Side.BUY, "10"), Decimal("50000"), T0)
    assert db.query("SELECT COUNT(*) AS n FROM futures_journal")[0]["n"] == 2
    assert futures.account(OWNER).open_orders() == []
    db.close()
