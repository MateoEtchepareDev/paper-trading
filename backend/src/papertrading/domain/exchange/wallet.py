from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from papertrading.domain.errors import (
    insufficient_balance_error,
    locked_funds_error,
    locked_insufficient_error,
    reservation_exists_error,
    reservation_has_locked_funds_error,
    reservation_not_found_error,
    shape_error,
)
from papertrading.domain.models import Balance

_ZERO = Decimal("0")


def _require_positive(amount: Decimal, name: str = "amount") -> None:
    if amount <= _ZERO:
        raise shape_error(name, f"{name} must be greater than 0")


def _require_non_negative(amount: Decimal, asset: str) -> None:
    if amount < _ZERO:
        raise shape_error(asset, f"balance of {asset} must not be negative")


class Wallet:
    def __init__(self, balances: Mapping[str, Decimal] | None = None) -> None:
        self._free: dict[str, Decimal] = {}
        self._locked: dict[str, Decimal] = {}
        self.replace(balances or {})

    def balance(self, asset: str) -> Balance:
        return Balance(asset, self._free.get(asset, _ZERO), self._locked.get(asset, _ZERO))

    def balances(self) -> list[Balance]:
        assets = sorted(set(self._free) | set(self._locked))
        found = [self.balance(asset) for asset in assets]
        return [b for b in found if b.total != _ZERO]

    def replace(self, balances: Mapping[str, Decimal]) -> None:
        for asset, amount in balances.items():
            _require_non_negative(amount, asset)
        self._free = {asset: amount for asset, amount in balances.items() if amount > _ZERO}
        self._locked = {}

    def restore(self, free: Mapping[str, Decimal], locked: Mapping[str, Decimal]) -> None:
        """Set free and locked amounts exactly, as saved. Used when the account is loaded."""
        for asset, amount in (*free.items(), *locked.items()):
            _require_non_negative(amount, asset)
        self._free = {asset: amount for asset, amount in free.items() if amount > _ZERO}
        self._locked = {asset: amount for asset, amount in locked.items() if amount > _ZERO}

    def credit(self, asset: str, amount: Decimal) -> None:
        _require_positive(amount)
        self._set_free(asset, self._free.get(asset, _ZERO) + amount)

    def debit_free(self, asset: str, amount: Decimal) -> None:
        _require_positive(amount)
        free = self._free.get(asset, _ZERO)
        if free < amount:
            raise insufficient_balance_error(asset, amount, free)
        self._set_free(asset, free - amount)

    def lock(self, asset: str, amount: Decimal) -> None:
        _require_positive(amount)
        free = self._free.get(asset, _ZERO)
        if free < amount:
            raise insufficient_balance_error(asset, amount, free)
        self._set_free(asset, free - amount)
        self._set_locked(asset, self._locked.get(asset, _ZERO) + amount)

    def unlock(self, asset: str, amount: Decimal) -> None:
        _require_positive(amount)
        locked = self._locked.get(asset, _ZERO)
        if locked < amount:
            raise locked_insufficient_error(asset, amount, locked)
        self._set_locked(asset, locked - amount)
        self._set_free(asset, self._free.get(asset, _ZERO) + amount)

    def debit_locked(self, asset: str, amount: Decimal) -> None:
        _require_positive(amount)
        locked = self._locked.get(asset, _ZERO)
        if locked < amount:
            raise locked_insufficient_error(asset, amount, locked)
        self._set_locked(asset, locked - amount)

    def locked_balances(self) -> list[Balance]:
        return [b for b in self.balances() if b.locked > _ZERO]

    def _set_free(self, asset: str, value: Decimal) -> None:
        if value == _ZERO:
            self._free.pop(asset, None)
        else:
            self._free[asset] = value

    def _set_locked(self, asset: str, value: Decimal) -> None:
        if value == _ZERO:
            self._locked.pop(asset, None)
        else:
            self._locked[asset] = value


class WalletKind(StrEnum):
    SPOT = "spot"
    FUTURES = "futures"
    MARGIN = "margin"  # F28: the cross margin account's wallet (transfers with spot only)


Amounts = dict[str, tuple[Decimal, Decimal]]  # asset -> (free, locked)


@dataclass(frozen=True, slots=True)
class WalletsSnapshot:
    spot: Amounts
    futures: Amounts
    reservations: dict[str, tuple["Wallet", Amounts]]


def _amounts(wallet: "Wallet") -> Amounts:
    return {b.asset: (b.free, b.locked) for b in wallet.balances()}


def _set_amounts(wallet: "Wallet", amounts: Amounts) -> None:
    wallet.restore(
        {asset: free for asset, (free, _) in amounts.items()},
        {asset: locked for asset, (_, locked) in amounts.items()},
    )


class Wallets:
    def __init__(self, balances: Mapping[str, Decimal] | None = None) -> None:
        self.spot: Wallet = Wallet(balances)
        self.futures: Wallet = Wallet()
        self._reservations: dict[str, Wallet] = {}

    def transfer(self, asset: str, amount: Decimal, from_: WalletKind, to: WalletKind) -> None:
        if from_ == to:
            raise shape_error("to", "transfer needs two different wallets")
        _require_positive(amount)
        self._wallet(from_).debit_free(asset, amount)
        self._wallet(to).credit(asset, amount)

    def reserve(self, owner_id: str, amounts: Mapping[str, Decimal]) -> Wallet:
        if owner_id in self._reservations:
            raise reservation_exists_error(owner_id)
        if not amounts:
            raise shape_error("amounts", "reserve needs at least one asset")
        for asset, amount in amounts.items():
            _require_positive(amount, asset)
            free = self.spot.balance(asset).free
            if free < amount:
                raise insufficient_balance_error(asset, amount, free)
        sub = Wallet()
        for asset, amount in amounts.items():
            self.spot.debit_free(asset, amount)
            sub.credit(asset, amount)
        self._reservations[owner_id] = sub
        return sub

    def reserve_from(self, owner_id: str, source: str, amounts: Mapping[str, Decimal]) -> Wallet:
        """Reserve from another reservation, a supervisor session's sub-wallet, instead of spot."""
        if owner_id in self._reservations:
            raise reservation_exists_error(owner_id)
        if not amounts:
            raise shape_error("amounts", "reserve needs at least one asset")
        origin = self.reserved(source)
        for asset, amount in amounts.items():
            _require_positive(amount, asset)
            free = origin.balance(asset).free
            if free < amount:
                raise insufficient_balance_error(asset, amount, free)
        sub = Wallet()
        for asset, amount in amounts.items():
            origin.debit_free(asset, amount)
            sub.credit(asset, amount)
        self._reservations[owner_id] = sub
        return sub

    def credit_reserved(self, owner_id: str, asset: str, amount: Decimal) -> None:
        """Return funds to a reservation (a child run's release to its session's sub-wallet)."""
        self.reserved(owner_id).credit(asset, amount)

    def adopt(self, owner_id: str, sub: Wallet) -> None:
        """Attach a reservation saved before a restart, so that release can find it again."""
        if owner_id in self._reservations:
            raise reservation_exists_error(owner_id)
        self._reservations[owner_id] = sub

    def sub_wallets(self) -> dict[str, Wallet]:
        """Live-run reservations by owner id. Read only."""
        return dict(self._reservations)

    def reserved(self, owner_id: str) -> Wallet:
        sub = self._reservations.get(owner_id)
        if sub is None:
            raise reservation_not_found_error(owner_id)
        return sub

    def release_plan(self, owner_id: str) -> dict[str, Decimal]:
        """The free amounts a release would return to spot. Changes nothing."""
        sub = self.reserved(owner_id)
        stuck = sub.locked_balances()
        if stuck:
            raise reservation_has_locked_funds_error(owner_id, stuck[0].asset, stuck[0].locked)
        return {b.asset: b.free for b in sub.balances() if b.free > _ZERO}

    def drop(self, owner_id: str) -> None:
        """Forget a reservation without moving funds (after its release is saved)."""
        self._reservations.pop(owner_id, None)

    def snapshot(self) -> "WalletsSnapshot":
        """Every wallet's amounts and every reservation, as they are now. Taken before a unit of
        change so that a failed save can put the in-memory wallets back exactly."""
        return WalletsSnapshot(
            spot=_amounts(self.spot),
            futures=_amounts(self.futures),
            reservations={owner: (sub, _amounts(sub)) for owner, sub in self._reservations.items()},
        )

    def restore(self, snap: "WalletsSnapshot") -> None:
        """Put back the amounts and the reservations of a snapshot. Reservations made after it
        are forgotten; ones released after it come back."""
        _set_amounts(self.spot, snap.spot)
        _set_amounts(self.futures, snap.futures)
        self._reservations = {}
        for owner, (sub, amounts) in snap.reservations.items():
            _set_amounts(sub, amounts)
            self._reservations[owner] = sub

    def release(self, owner_id: str) -> dict[str, Decimal]:
        moved = self.release_plan(owner_id)
        for asset, amount in moved.items():
            self.spot.credit(asset, amount)
        self.drop(owner_id)
        return moved

    def top_up(self, asset: str, amount: Decimal) -> None:
        self.spot.credit(asset, amount)

    def reset(self, balances: Mapping[str, Decimal]) -> None:
        if self._reservations:
            raise reservation_exists_error(next(iter(self._reservations)))
        for wallet in (self.spot, self.futures):
            stuck = wallet.locked_balances()
            if stuck:
                raise locked_funds_error(stuck[0].asset, stuck[0].locked)
        self.spot.replace(balances)
        self.futures.replace({})

    def _wallet(self, kind: WalletKind) -> Wallet:
        return self.spot if kind is WalletKind.SPOT else self.futures
