# F05 Account: order lifecycle, wallets and reservations (spot)

Status: todo. Requirements: R4, R17, R19. Depends on F03.

## Goal

The paper account that every order goes through, whoever places it (person, LLM, strategy or bot): place, lock funds, fill, charge commission, cancel, expire, OCO pairs, and wallets with free and locked balances, transfers and bot reservations. Pure domain code. Matching (when an order fills) is F06.

## Scope

In: `Wallet`, `Wallets` (spot and futures wallets, transfers), reservations for bots and strategies, `Account` (order book of open orders, ids, place, cancel, apply_fill, expire, OCO), the event list.
Out: deciding when and at what price orders fill (F06), futures margin (F25), OTO and OTOCO (F26).

## Files

```
backend/src/papertrading/domain/exchange/wallet.py
backend/src/papertrading/domain/exchange/account.py
backend/src/papertrading/domain/exchange/events.py
backend/tests/domain/test_wallet.py
backend/tests/domain/test_account.py
```

## Interfaces

**wallet.py**

```python
class Wallet:                                   # mutable
    def __init__(self, balances: Mapping[str, Decimal] | None = None) -> None
    def balance(self, asset: str) -> Balance    # zero balance if unknown
    def balances(self) -> list[Balance]         # non-zero only, sorted by asset
    def credit(self, asset: str, amount: Decimal) -> None
    def debit_free(self, asset: str, amount: Decimal) -> None     # raises insufficient_balance
    def lock(self, asset: str, amount: Decimal) -> None           # free -> locked, raises insufficient_balance
    def unlock(self, asset: str, amount: Decimal) -> None         # locked -> free
    def debit_locked(self, asset: str, amount: Decimal) -> None   # spend from locked

class WalletKind(StrEnum): SPOT = "spot", FUTURES = "futures"

class Wallets:
    spot: Wallet; futures: Wallet
    def transfer(self, asset: str, amount: Decimal, from_: WalletKind, to: WalletKind) -> None
    def reserve(self, owner_id: str, amounts: Mapping[str, Decimal]) -> Wallet   # moves free spot funds into a new sub-wallet
    def reserved(self, owner_id: str) -> Wallet
    def release(self, owner_id: str) -> dict[str, Decimal]   # cancels nothing; moves every free balance back to spot, returns them
    def top_up(self, asset: str, amount: Decimal) -> None     # person only (enforced in application)
    def reset(self, balances: Mapping[str, Decimal]) -> None  # person only; fails if any reservation exists
```

Amounts must be > 0. Negative balances are impossible: every method checks before changing anything. `release` fails with `reservation_has_locked_funds` if the sub-wallet still has locked funds (the caller must cancel the owner's orders first).

**events.py**

```python
class EventType(StrEnum): ORDER_NEW, ORDER_FILLED, ORDER_PARTIALLY_FILLED, ORDER_CANCELED,
                          ORDER_EXPIRED, ORDER_REJECTED, TRADE, BALANCE
@dataclass(frozen=True) class Event: type: EventType; time: int; order_id: int | None; data: Mapping[str, str]
```

**account.py**

```python
class Account:
    def __init__(self, wallet: Wallet, symbols: Mapping[str, SymbolInfo], fees: FeeSchedule,
                 owner_id: str | None = None) -> None
    def place(self, req: OrderRequest, ref_price: Decimal, now: int) -> Order
    def place_oco(self, above: OrderRequest, below: OrderRequest, ref_price: Decimal, now: int) -> tuple[Order, Order]
    def cancel(self, order_id: int, now: int) -> Order
    def cancel_all(self, symbol: str | None, now: int) -> list[Order]
    def apply_fill(self, order_id: int, price: Decimal, qty: Decimal, is_maker: bool, now: int,
                   bnb_quote_price: Decimal | None = None) -> Fill
    def expire(self, order_id: int, now: int) -> Order          # IOC/FOK leftovers, OCO siblings
    def mark_triggered(self, order_id: int, now: int) -> None   # stop reached; cancels an OCO sibling
    def open_orders(self, symbol: str | None = None) -> list[Order]
    def order(self, order_id: int) -> Order                     # open or closed
    def history(self) -> list[Order]; def fills(self) -> list[Fill]
    def drain_events(self) -> list[Event]
```

**Place.** Run `validate_order` (F03). Then lock funds, as Binance spot does:

| Order | Locks |
|-------|-------|
| BUY LIMIT, LIMIT_MAKER, STOP_LOSS_LIMIT, TAKE_PROFIT_LIMIT | `price * quantity` of the quote asset |
| BUY MARKET with `quote_order_qty` | `quote_order_qty` of the quote asset |
| BUY MARKET with `quantity`, BUY STOP_LOSS, BUY TAKE_PROFIT | `ref_price * quantity * 1.05` of the quote asset (5% buffer); the unused part is unlocked when the order closes |
| Any SELL | `quantity` of the base asset |

If the lock fails, the order is not stored and `DomainError(insufficient_balance)` is raised with the free amount and the amount needed in the hint. Order ids are counted from 1 per account. `client_order_id` defaults to `pt-<order_id>`. A duplicate open `client_order_id` is rejected (`duplicate_client_order_id`, Binance -2010 "Duplicate order sent.").

**OCO.** Binance's rule: one leg above the price and one below. For a SELL OCO: above is LIMIT_MAKER (take profit) and below is STOP_LOSS or STOP_LOSS_LIMIT. For a BUY OCO: above is STOP_LOSS or STOP_LOSS_LIMIT and below is LIMIT_MAKER. Both legs share one lock (the larger of the two needs) and one `order_list_id`. When either leg fills (even partly) or triggers, the other is expired (status EXPIRED, as Binance reports it). Wrong combinations raise `order_shape` with a hint describing the valid pair.

**Fill.** `apply_fill` checks that `qty` is not more than what is left. It computes the commission with F03 `commission` (using the account's BNB balance), then:

- **BUY:** spend `price * qty` from the locked quote, credit `qty` base minus the commission if paid in base. For LIMIT buys filled below the limit price, unlock the difference.
- **SELL:** spend `qty` from the locked base, credit `price * qty` quote minus the commission if paid in quote.
- **BNB commission:** taken from free BNB.
- It updates `executed_qty`, `cummulative_quote_qty`, `status` (PARTIALLY_FILLED or FILLED) and `update_time`. When the order is FILLED, it unlocks any leftover lock.
- Trade ids are counted from 1 per account. Each step adds events.

**Cancel / expire.** Allowed only for NEW or PARTIALLY_FILLED (`order_not_open`, Binance -2011 "Unknown order sent."). Unlocks what is left. Cancelling one OCO leg cancels both (Binance behaviour).

**Invariant** (checked by tests after every operation): for each asset, `locked` equals the sum of what the open orders still lock.

## Tasks

1. One builder: everything above.

## Acceptance criteria

- **AC1** Wallet: credit, debit, lock, unlock and debit_locked keep balances right. Every overdraw raises `insufficient_balance` and changes nothing.
- **AC2** Wallets: transfer between spot and futures; reserve and release for two owners; release refuses while funds are locked; reset refuses while a reservation exists.
- **AC3** Place locks the amounts in the table for every row, and rejects with `insufficient_balance` and a hint when funds are short. Filter errors from F03 come through unchanged.
- **AC4** A BUY LIMIT filled in two parts at or below the limit, with taker and maker fees, ends with the exact base and quote balances (worked by hand in the test), status FILLED and no leftover lock. The same holds for a SELL, and for both with BNB commission.
- **AC5** Cancel and expire unlock the rest. Cancelling a closed order raises `order_not_open`.
- **AC6** OCO: valid pairs for BUY and SELL are accepted. A wrong pair is rejected. A fill or trigger on one leg expires the other. Cancelling one leg cancels both. There is a single shared lock.
- **AC7** The locked-funds invariant holds after every step of a random sequence of 200 operations (seeded) on BTCUSDT and ETHBTC.
- **AC8** Events are emitted in order for new, partial fill, fill, cancel and expire. All gates are clean, and pyright strict passes on `domain/`.

## Test plan

Unit tests with the F03 fixtures. Hand-worked numbers for AC4. A seeded property-style test for AC7 (no extra libraries needed).

## Progress

- 2026-12-07: spec written. Builder started.

## Result

_Not finished._
