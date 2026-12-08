"""F33 fix A: a snapshot of every wallet and reservation puts them all back exactly, including
reservations made, released or changed after it. This is what a failed unit of change restores."""

from decimal import Decimal

from papertrading.domain.exchange.wallet import Wallets

D = Decimal


def amounts(w: Wallets) -> dict[str, tuple[Decimal, Decimal]]:
    return {b.asset: (b.free, b.locked) for b in w.spot.balances()}


def test_a_restored_snapshot_brings_back_spot_and_every_reservation() -> None:
    w = Wallets({"USDT": D(1000)})
    w.reserve("agent:A", {"USDT": D(300)})
    w.reserve_from("live:L1", "agent:A", {"USDT": D(100)})
    snap = w.snapshot()
    spot_before = amounts(w)
    agent_before = dict((b.asset, (b.free, b.locked)) for b in w.reserved("agent:A").balances())

    # A failed unit: the child is released into the session, a new child is funded, and the
    # session's wallet is changed.
    w.credit_reserved("agent:A", "USDT", D(100))
    w.release("live:L1")
    w.reserve_from("live:L2", "agent:A", {"USDT": D(50)})
    w.spot.debit_free("USDT", D(1))

    w.restore(snap)

    assert amounts(w) == spot_before
    assert dict((b.asset, (b.free, b.locked)) for b in w.reserved("agent:A").balances()) == (
        agent_before
    )
    assert w.sub_wallets().keys() == {"agent:A", "live:L1"}


def test_a_reservation_released_inside_a_failed_unit_comes_back() -> None:
    w = Wallets({"USDT": D(500)})
    w.reserve("live:L1", {"USDT": D(200)})
    snap = w.snapshot()
    w.release("live:L1")
    assert "live:L1" not in w.sub_wallets()
    w.restore(snap)
    assert w.reserved("live:L1").balance("USDT").free == D(200)
    assert w.spot.balance("USDT").free == D(300)
