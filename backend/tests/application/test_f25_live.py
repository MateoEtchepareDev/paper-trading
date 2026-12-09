"""F25 B1: live futures on the fake live market. Every number is worked by hand in the comments."""

from decimal import Decimal
from pathlib import Path

from application.f25_live_support import (
    HOUR,
    OWNER,
    SYMBOL,
    T0,
    feed_kinds,
    live,
    open_db,
    reconcile,
    trade,
)
from papertrading.domain.models import Side


def test_open_partial_close_and_full_close_with_fees_and_pnl(tmp_path: Path) -> None:
    # 1,000 USDT, 10x isolated, taker fee 0.1%.
    # Open 0.1 BTC at 50,000: notional 5,000, margin 500, fee 5.00. free 495.00, locked 500.00.
    # Close 0.04 at 51,000: realised (51,000 - 50,000) x 0.04 = +40.00; margin released
    #   500 x 0.4 = 200; fee 0.1% x 2,040 = 2.04. free 495 + 200 + 40 - 2.04 = 732.96, locked 300.
    # Close 0.06 at 49,000: realised (49,000 - 50,000) x 0.06 = -60.00; margin 300 released;
    #   fee 0.1% x 2,940 = 2.94. free 732.96 + 300 - 60 - 2.94 = 970.02, locked 0.
    # Net P&L -20.00, fees 9.98: 1,000 - 9.98 - 20.00 = 970.02.
    db = open_db(tmp_path / "t.db")
    futures = live(db)
    futures.on_mark(SYMBOL, Decimal("50000"), Decimal("0.0001"), T0 + HOUR)
    futures.deposit(OWNER, Decimal("1000"), T0)
    futures.set_leverage(OWNER, SYMBOL, 10, T0 + HOUR)
    trade(futures, Side.BUY, "0.1", "50000", T0 + HOUR)
    account = futures.account(OWNER)
    assert account.wallet.balance("USDT").free == Decimal("495")
    assert account.wallet.balance("USDT").locked == Decimal("500")

    trade(futures, Side.SELL, "0.04", "51000", T0 + 2 * HOUR)
    assert account.wallet.balance("USDT").free == Decimal("732.96")
    assert account.wallet.balance("USDT").locked == Decimal("300")
    assert account.positions(SYMBOL)[0].size == Decimal("0.06")

    trade(futures, Side.SELL, "0.06", "49000", T0 + 3 * HOUR)
    assert account.wallet.balance("USDT").total == Decimal("970.02")
    assert account.wallet.balance("USDT").locked == Decimal("0")
    assert account.positions(SYMBOL) == []
    realised = [row.amount for row in account.ledger() if row.kind == "realised_pnl"]
    assert realised == [Decimal("40"), Decimal("-60")]
    assert sum(r.amount for r in account.ledger() if r.kind == "fee") == Decimal("-9.98")
    reconcile(futures)
    db.close()


def test_liquidation_from_a_scripted_mark_move_and_margin_call(tmp_path: Path) -> None:
    # 2,600 USDT, 20x isolated long 1 BTC at 50,000: margin 2,500, fee 50. free 50, locked 2,500.
    # Bracket 1: MMR 0.4%, cum 0. Liquidation price with WB 2,500:
    #   LP = (2,500 - 50,000) / (0.004 - 1) = 47,690.76.
    # Margin ratio at mark m = 0.004 m / (2,500 + m - 50,000). At 47,700: 190.80 / 200 = 0.954,
    #   so a margin call (>= 0.8) and no liquidation (47,700 is above LP).
    # At 47,000 the low is through LP: closed at LP. Realised (47,690.76 - 50,000) = -2,309.24.
    #   Clearance fee = the maintenance margin at LP = 0.004 x 47,690.76 = 190.76.
    #   Margin left = 2,500 - 2,309.24 - 190.76 = 0. The wallet keeps the 50 of fee: 2,600 - 2,550.
    db = open_db(tmp_path / "t.db")
    futures = live(db)
    futures.on_mark(SYMBOL, Decimal("50000"), Decimal("0.0001"), T0 + HOUR)
    futures.deposit(OWNER, Decimal("2600"), T0)
    futures.set_leverage(OWNER, SYMBOL, 20, T0 + HOUR)
    trade(futures, Side.BUY, "1", "50000", T0 + HOUR)

    drafts = futures.on_mark(SYMBOL, Decimal("48000"), Decimal("0.0001"), T0 + 2 * HOUR)
    assert drafts == []
    drafts = futures.on_mark(SYMBOL, Decimal("47700"), Decimal("0.0001"), T0 + 3 * HOUR)
    assert [d.kind for d in drafts] == ["margin_call"]
    assert futures.account(OWNER).liquidations == []

    drafts = futures.on_mark(SYMBOL, Decimal("47000"), Decimal("0.0001"), T0 + 4 * HOUR)
    assert [d.kind for d in drafts] == ["liquidation"]
    event = futures.account(OWNER).liquidations[0]
    assert abs(event.price - Decimal("47690.76")) < Decimal("0.01")
    assert abs(event.realised - Decimal("-2309.24")) < Decimal("0.01")
    assert abs(event.clearance_fee - Decimal("190.76")) < Decimal("0.01")
    account = futures.account(OWNER)
    assert account.positions(SYMBOL) == []
    assert account.wallet.balance("USDT").locked == Decimal("0")
    assert abs(account.wallet.balance("USDT").total - Decimal("50")) < Decimal("0.01")
    reconcile(futures)
    assert "liquidation" in feed_kinds(db)
    assert "margin_call" in feed_kinds(db)
    db.close()


def test_funding_is_charged_at_the_funding_time(tmp_path: Path) -> None:
    # 10,000 USDT, 10x isolated long 1 BTC at 50,000: margin 5,000, fee 50.
    #   free 4,950, locked 5,000.
    # Funding times are every 8 hours (00, 08, 16 UTC). The rate and mark in effect before a
    #   funding time are the previous update's: 0.01% at 50,000.
    # 08:00: long pays 1 x 50,000 x 0.0001 = 5.00 (the update at 08:01 carries 0.02%).
    #   Margin 5,000 - 5 = 4,995. Total 10,000 - 50 - 5 = 9,945.
    # Nothing is charged at 07:59 (no funding time passed).
    # 16:00: long pays 1 x 51,000 x 0.0002 = 10.20 (rate from the 08:01 update, mark 51,000).
    #   Total 9,945 - 10.20 = 9,934.80.
    db = open_db(tmp_path / "t.db")
    futures = live(db)
    futures.on_mark(SYMBOL, Decimal("50000"), Decimal("0.0001"), T0 + HOUR)
    futures.deposit(OWNER, Decimal("10000"), T0)
    futures.set_leverage(OWNER, SYMBOL, 10, T0 + HOUR)
    trade(futures, Side.BUY, "1", "50000", T0 + HOUR)
    account = futures.account(OWNER)

    assert (
        futures.on_mark(SYMBOL, Decimal("50000"), Decimal("0.0001"), T0 + 8 * HOUR - 60_000) == []
    )
    assert account.ledger()[-1].kind == "fee"

    drafts = futures.on_mark(SYMBOL, Decimal("51000"), Decimal("0.0002"), T0 + 8 * HOUR + 60_000)
    assert [d.kind for d in drafts] == ["funding"]
    assert account.wallet.balance("USDT").total == Decimal("9945")
    funding = [row.amount for row in account.ledger() if row.kind == "funding"]
    assert funding == [Decimal("-5")]

    futures.on_mark(SYMBOL, Decimal("51000"), Decimal("0.0002"), T0 + 15 * HOUR)
    assert [row.amount for row in account.ledger() if row.kind == "funding"] == [Decimal("-5")]
    futures.on_mark(SYMBOL, Decimal("52000"), Decimal("0.0002"), T0 + 16 * HOUR + 60_000)
    assert [row.amount for row in account.ledger() if row.kind == "funding"] == [
        Decimal("-5"),
        Decimal("-10.2"),
    ]
    assert account.wallet.balance("USDT").total == Decimal("9934.8")
    assert "funding" in feed_kinds(db)
    reconcile(futures)
    db.close()
