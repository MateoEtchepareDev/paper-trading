from collections.abc import Callable
from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.wallet import Wallet, WalletKind, Wallets
from papertrading.domain.models import Balance

D = Decimal


def _bal(wallet: Wallet, asset: str) -> tuple[Decimal, Decimal]:
    b = wallet.balance(asset)
    return b.free, b.locked


def test_credit_debit_lock_unlock_and_debit_locked_keep_balances() -> None:
    w = Wallet({"USDT": D("1000")})
    w.credit("USDT", D("50.5"))
    assert _bal(w, "USDT") == (D("1050.5"), D("0"))
    w.debit_free("USDT", D("0.5"))
    assert _bal(w, "USDT") == (D("1050"), D("0"))
    w.lock("USDT", D("300"))
    assert _bal(w, "USDT") == (D("750"), D("300"))
    w.unlock("USDT", D("100"))
    assert _bal(w, "USDT") == (D("850"), D("200"))
    w.debit_locked("USDT", D("200"))
    assert _bal(w, "USDT") == (D("850"), D("0"))


def test_unknown_asset_has_zero_balance_and_is_not_listed() -> None:
    w = Wallet()
    assert _bal(w, "BTC") == (D("0"), D("0"))
    assert w.balances() == []


def test_balances_are_non_zero_and_sorted() -> None:
    w = Wallet({"USDT": D("5"), "BTC": D("1"), "ETH": D("0")})
    w.lock("BTC", D("1"))
    assert w.balances() == [
        Balance("BTC", D("0"), D("1")),
        Balance("USDT", D("5"), D("0")),
    ]


@pytest.mark.parametrize(
    ("call", "setup"),
    [
        (lambda w: w.debit_free("USDT", D("101")), {"USDT": "100"}),
        (lambda w: w.lock("USDT", D("101")), {"USDT": "100"}),
        (lambda w: w.lock("BTC", D("1")), {"USDT": "100"}),
        (lambda w: w.unlock("USDT", D("1")), {"USDT": "100"}),
        (lambda w: w.debit_locked("USDT", D("1")), {"USDT": "100"}),
        (lambda w: w.unlock("USDT", D("51")), {"USDT": "100"}),
    ],
)
def test_overdraw_raises_and_changes_nothing(
    call: Callable[[Wallet], None], setup: dict[str, str]
) -> None:
    w = Wallet({k: D(v) for k, v in setup.items()})
    before = w.balances()
    with pytest.raises(DomainError) as exc:
        call(w)
    assert exc.value.info.code == ErrorCode.INSUFFICIENT_BALANCE
    assert w.balances() == before


def test_overdraw_error_carries_hint_with_free_and_needed() -> None:
    w = Wallet({"USDT": D("100")})
    with pytest.raises(DomainError) as exc:
        w.lock("USDT", D("120.5"))
    assert exc.value.info.hint is not None
    assert "needs 120.5 USDT" in exc.value.info.hint
    assert "free is 100 USDT" in exc.value.info.hint


@pytest.mark.parametrize("amount", [D("0"), D("-1")])
def test_non_positive_amounts_are_rejected(amount: Decimal) -> None:
    w = Wallet({"USDT": D("100")})
    with pytest.raises(DomainError) as exc:
        w.credit("USDT", amount)
    assert exc.value.info.code == ErrorCode.ORDER_SHAPE
    assert w.balance("USDT").free == D("100")


def test_negative_initial_balance_is_rejected() -> None:
    with pytest.raises(DomainError):
        Wallet({"USDT": D("-1")})


def test_transfer_moves_between_spot_and_futures_and_refuses_overdraw() -> None:
    ws = Wallets({"USDT": D("100")})
    ws.transfer("USDT", D("40"), WalletKind.SPOT, WalletKind.FUTURES)
    assert _bal(ws.spot, "USDT") == (D("60"), D("0"))
    assert _bal(ws.futures, "USDT") == (D("40"), D("0"))
    ws.transfer("USDT", D("40"), WalletKind.FUTURES, WalletKind.SPOT)
    assert _bal(ws.spot, "USDT") == (D("100"), D("0"))
    with pytest.raises(DomainError) as exc:
        ws.transfer("USDT", D("1000"), WalletKind.SPOT, WalletKind.FUTURES)
    assert exc.value.info.code == ErrorCode.INSUFFICIENT_BALANCE
    assert _bal(ws.spot, "USDT") == (D("100"), D("0"))


def test_reserve_two_owners_and_release_returns_free_funds() -> None:
    ws = Wallets({"USDT": D("1000"), "BTC": D("1")})
    bot = ws.reserve("bot-1", {"USDT": D("300")})
    llm = ws.reserve("llm-1", {"USDT": D("200"), "BTC": D("0.5")})
    assert _bal(ws.spot, "USDT") == (D("500"), D("0"))
    assert _bal(ws.spot, "BTC") == (D("0.5"), D("0"))
    assert ws.reserved("bot-1") is bot
    assert ws.reserved("llm-1") is llm
    assert _bal(bot, "USDT") == (D("300"), D("0"))

    released = ws.release("bot-1")
    assert released == {"USDT": D("300")}
    assert _bal(ws.spot, "USDT") == (D("800"), D("0"))
    with pytest.raises(DomainError) as exc:
        ws.reserved("bot-1")
    assert exc.value.info.code == ErrorCode.RESERVATION_NOT_FOUND


def test_reserve_refuses_duplicate_owner_and_overdraw_without_changes() -> None:
    ws = Wallets({"USDT": D("100")})
    ws.reserve("bot-1", {"USDT": D("10")})
    with pytest.raises(DomainError) as dup:
        ws.reserve("bot-1", {"USDT": D("1")})
    assert dup.value.info.code == ErrorCode.RESERVATION_EXISTS
    with pytest.raises(DomainError) as short:
        ws.reserve("bot-2", {"USDT": D("50"), "BTC": D("1")})
    assert short.value.info.code == ErrorCode.INSUFFICIENT_BALANCE
    assert _bal(ws.spot, "USDT") == (D("90"), D("0"))
    with pytest.raises(DomainError):
        ws.reserved("bot-2")


def test_release_refuses_while_funds_are_locked() -> None:
    ws = Wallets({"USDT": D("100")})
    sub = ws.reserve("bot-1", {"USDT": D("100")})
    sub.lock("USDT", D("60"))
    with pytest.raises(DomainError) as exc:
        ws.release("bot-1")
    assert exc.value.info.code == ErrorCode.RESERVATION_HAS_LOCKED_FUNDS
    assert ws.reserved("bot-1") is sub
    sub.unlock("USDT", D("60"))
    assert ws.release("bot-1") == {"USDT": D("100")}


def test_reset_refuses_while_a_reservation_exists_and_clears_futures() -> None:
    ws = Wallets({"USDT": D("100")})
    ws.transfer("USDT", D("10"), WalletKind.SPOT, WalletKind.FUTURES)
    ws.reserve("bot-1", {"USDT": D("50")})
    with pytest.raises(DomainError) as exc:
        ws.reset({"USDT": D("500")})
    assert exc.value.info.code == ErrorCode.RESERVATION_EXISTS
    ws.release("bot-1")
    ws.reset({"USDT": D("500"), "BTC": D("2")})
    assert _bal(ws.spot, "USDT") == (D("500"), D("0"))
    assert _bal(ws.spot, "BTC") == (D("2"), D("0"))
    assert ws.futures.balances() == []


def test_top_up_credits_spot() -> None:
    ws = Wallets()
    ws.top_up("USDT", D("25"))
    assert _bal(ws.spot, "USDT") == (D("25"), D("0"))
