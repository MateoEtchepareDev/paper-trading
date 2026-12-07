# F05 Account: order lifecycle, wallets and reservations (spot)

Status: **done** (2026-12-07). Requirements: R4, R17, R19. Depends on F03.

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

- 2026-12-07: spec written. Built (108 tests, 310 total). Tester started. Notes: SELL MARKET with quote_order_qty rejected (Binance allows it; later); BNB-fee detection compares amounts (tester probes BNBUSDT).
- 2026-12-07: tester: 35 of 39 probes pass (BNB paths, locks, invariant OK). BUG-1: a full fill of one OCO leg raises and half-applies when the wallet cannot re-lock. GAP-1: a quote-sized MARKET BUY filled above the reference price breaks its lock. Lead decision for GAP-1: such orders are capped by the remaining quote (Binance behaviour) and the matcher sizes qty from the fill price. Fix round 1 sent to the builder: expire the sibling first, make apply_fill all-or-nothing, cap quote orders by quote.
- 2026-12-07: fix round 1 done (6 regression tests; 2 tester tests adjusted to the GAP-1 decision). Lead verified independently. Done.

## Result

**Finished:** 2026-12-07.

**How to test it:**

```
uv run pytest backend/tests/domain/test_wallet.py backend/tests/domain/test_account.py backend/tests/domain/test_f05_tester.py
```

**How it was tested:**

- 108 builder tests: every lock-table row, hand-worked partial fills with maker and taker fees and BNB, OCO rules, events, and a seeded run of 200 random operations checking the locked-funds invariant after each step.
- 39 tester tests with independent hand numbers. For example, a BUY 0.1 @ 60000 filled in two parts leaves 4004 USDT and 0.0999 BTC, and the BNB fees are 0.002995 and 0.0045 BNB. Also checked: BNBUSDT has no double fee charge, a market buy's 5% buffer is released, nothing is stored when funds are short, duplicate client ids are refused, and reserved funds cannot be released while locked.
- The tester found BUG-1: a full fill of one OCO leg raised and half-applied when the wallet could not re-lock. It also found GAP-1: a quote-sized market buy filled above the reference price broke its lock.
- Fix round 1: the sibling leg is expired first, `apply_fill` is all-or-nothing, and quote-sized market buys are capped by the remaining quote (Binance behaviour). 6 regression tests were added.
- The lead re-checked independently: the OCO full fill with exactly 0.1 BTC gives 6993 USDT; spending 1000 USDT at 60500 buys 0.01652 BTC and leaves 9000.54 USDT with nothing locked; a refused fill changes nothing.

**Known limits and notes:**

- SELL MARKET with `quote_order_qty` is rejected for now (Binance allows it).
- `Wallets.reset` also refuses while spot funds are locked.
- BALANCE events are emitted after each operation for the assets it touched.
- When one OCO leg triggers, the other leg is EXPIRED and the triggered leg stays NEW until it fills.
