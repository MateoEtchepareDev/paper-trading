# F03 Domain models, errors, exchange rules and fees (spot)

Status: **done** (2026-12-07). Requirements: R3, R4, R9, R17. Covers status rows F03 and F04 in one loop.

## Goal

The shared exchange model that backtests, live runs, bots and manual trading all use: the core models with Binance's names, typed errors with fix hints, Binance's symbol filters, and the fee and commission rules. Pure domain code: no I/O.

## Scope

In: models, errors, order request validation against symbol filters, fee and commission calculation, helpers to size orders by quote amount or % of balance.
Out: matching and order lifecycle (F05), wallet (F05), futures fields (F25), loading real market info (F08).

## Decisions

- **Money is `Decimal`.** Prices, quantities, balances and fees use `decimal.Decimal`, as Binance sends decimal strings and filters need exact steps. Candles keep `float` (they come from data and feed metrics). Convert with `Decimal(str(x))`.
- **Binance names** for enums and statuses, so the LLM and the trader see the same words as on Binance.
- **Reject like Binance:** filters do not round silently. A bad price or quantity is rejected, with Binance's code and message plus our hint. Rounding helpers exist for callers that want to build a valid order.

## Files

```
backend/src/papertrading/domain/models.py
backend/src/papertrading/domain/errors.py
backend/src/papertrading/domain/exchange/__init__.py
backend/src/papertrading/domain/exchange/symbols.py   # SymbolInfo and filters
backend/src/papertrading/domain/exchange/rules.py     # validate_order, rounding, sizing
backend/src/papertrading/domain/exchange/fees.py      # FeeSchedule, commission
backend/tests/domain/__init__.py
backend/tests/domain/fixtures.py                       # BTCUSDT, ETHBTC, BNBUSDT SymbolInfo
backend/tests/domain/test_models.py
backend/tests/domain/test_rules.py
backend/tests/domain/test_fees.py
```

## Interfaces

All dataclasses `frozen=True, slots=True` unless stated. Enums are `StrEnum` with Binance values.

**models.py**

```python
class Side(StrEnum): BUY, SELL
class OrderType(StrEnum): MARKET, LIMIT, LIMIT_MAKER, STOP_LOSS, STOP_LOSS_LIMIT, TAKE_PROFIT, TAKE_PROFIT_LIMIT
class TimeInForce(StrEnum): GTC, IOC, FOK
class OrderStatus(StrEnum): NEW, PARTIALLY_FILLED, FILLED, CANCELED, REJECTED, EXPIRED
class OrderSource(StrEnum): MANUAL = "manual", LLM = "llm", STRATEGY = "strategy", BOT = "bot"

@dataclass Candle: t: int (open time, ms UTC), o, h, l, c, v: float

@dataclass OrderRequest:
    symbol: str; side: Side; type: OrderType
    quantity: Decimal | None = None          # base asset
    quote_order_qty: Decimal | None = None   # MARKET only: spend/receive this much quote
    price: Decimal | None = None             # limit price
    stop_price: Decimal | None = None
    trailing_delta: int | None = None        # basis points, STOP_LOSS* / TAKE_PROFIT* only
    time_in_force: TimeInForce | None = None
    client_order_id: str | None = None
    source: OrderSource = OrderSource.LLM
    source_id: str | None = None             # strategy or bot id

@dataclass Order:  (not frozen: status and filled amounts change)
    order_id: int; client_order_id: str; symbol: str; side: Side; type: OrderType
    time_in_force: TimeInForce | None; orig_qty: Decimal; orig_quote_order_qty: Decimal | None
    price: Decimal | None; stop_price: Decimal | None; trailing_delta: int | None
    status: OrderStatus; executed_qty: Decimal; cummulative_quote_qty: Decimal
    time: int; update_time: int; source: OrderSource; source_id: str | None
    order_list_id: int = -1                  # OCO/OTO group, -1 when none

@dataclass Fill:
    trade_id: int; order_id: int; symbol: str; side: Side; price: Decimal; qty: Decimal
    quote_qty: Decimal; commission: Decimal; commission_asset: str; is_maker: bool; time: int

@dataclass Balance: asset: str; free: Decimal; locked: Decimal   (property total)
```

`OrderRequest` checks its own shape in `__post_init__` and raises `DomainError` (see the table of shape rules below).

**Shape rules** (Binance spot): which fields each type needs.

| Type | Required | Not allowed |
|------|----------|-------------|
| MARKET | exactly one of `quantity`, `quote_order_qty` | price, stop_price, time_in_force |
| LIMIT | quantity, price, time_in_force | quote_order_qty |
| LIMIT_MAKER | quantity, price | time_in_force, quote_order_qty |
| STOP_LOSS, TAKE_PROFIT | quantity, and stop_price or trailing_delta | price, time_in_force |
| STOP_LOSS_LIMIT, TAKE_PROFIT_LIMIT | quantity, price, time_in_force, and stop_price or trailing_delta | quote_order_qty |

Quantities and prices must be > 0. `trailing_delta` must be 10 to 2000 (Binance's range).

**errors.py**

```python
@dataclass(frozen=True) class ErrorInfo: code: str; message: str; hint: str | None = None
                                        location: str | None = None; binance_code: int | None = None
                                        details: Mapping[str, str] = {}
class DomainError(Exception): info: ErrorInfo   (str(err) == info.message)
```

Plus a catalogue `ErrorCode(StrEnum)` with at least: `order_shape`, `unknown_symbol`, `symbol_not_trading`, `order_type_not_allowed`, `filter_price`, `filter_lot_size`, `filter_market_lot_size`, `filter_notional`, `filter_min_notional`, `would_take`, `insufficient_balance`. Messages are in English and copy Binance's wording, for example `Filter failure: PRICE_FILTER` with `binance_code=-1013`, and `Order would immediately match and take.` and `Account has insufficient balance for requested action.` with `-2010`. Each has a hint that says how to fix it, with the numbers (for example: `price must be a multiple of tick size 0.01; nearest valid: 64123.45`).

**symbols.py**

```python
@dataclass PriceFilter: min_price, max_price, tick_size: Decimal          # 0 means "no limit"
@dataclass LotSizeFilter: min_qty, max_qty, step_size: Decimal
@dataclass NotionalFilter: min_notional: Decimal; apply_min_to_market: bool
                           max_notional: Decimal; apply_max_to_market: bool; avg_price_mins: int
@dataclass SymbolInfo: symbol, base_asset, quote_asset: str; status: str ("TRADING")
                       base_precision, quote_precision: int
                       order_types: frozenset[OrderType]; oco_allowed, oto_allowed: bool
                       price_filter: PriceFilter; lot_size: LotSizeFilter
                       market_lot_size: LotSizeFilter | None; notional: NotionalFilter | None
```

**rules.py**

```python
def validate_order(req: OrderRequest, info: SymbolInfo, ref_price: Decimal) -> None
```

Checks in Binance's order: symbol matches and is `TRADING`; type allowed; `PRICE_FILTER` on `price` and `stop_price` (range, and `(p - min_price) % tick_size == 0` when tick > 0); `LOT_SIZE` on quantity (or `MARKET_LOT_SIZE` for MARKET if present and step > 0); `NOTIONAL` with `price * qty` for limit types and `ref_price * qty` (or `quote_order_qty`) for MARKET when `apply_*_to_market`. `ref_price` is the average price the caller supplies.

```python
def would_take(req: OrderRequest, best_bid: Decimal, best_ask: Decimal) -> bool  # LIMIT_MAKER check
def round_price(p: Decimal, f: PriceFilter) -> Decimal      # down to tick
def round_qty(q: Decimal, f: LotSizeFilter) -> Decimal       # down to step
def qty_for_quote(quote: Decimal, price: Decimal, info: SymbolInfo) -> Decimal   # rounded, valid or raises
def qty_for_percent(pct: Decimal, free: Decimal, side: Side, price: Decimal, info: SymbolInfo) -> Decimal
```

`qty_for_percent`: BUY uses `pct` of free quote, SELL uses `pct` of free base. `pct` is 0 to 100.

**fees.py**

```python
@dataclass FeeSchedule: maker: Decimal = 0.001; taker: Decimal = 0.001
                        bnb_discount: Decimal = 0.25; use_bnb: bool = False
def commission(fill_side: Side, price: Decimal, qty: Decimal, is_maker: bool, info: SymbolInfo,
               fees: FeeSchedule, bnb_free: Decimal = 0, bnb_quote_price: Decimal | None = None
               ) -> tuple[Decimal, str]
```

Rules (Binance spot): without BNB, a BUY pays in the base asset (`qty * rate`) and a SELL in the quote asset (`price * qty * rate`). With `use_bnb`, a known `bnb_quote_price` and enough `bnb_free`, the fee is `price * qty * rate * (1 - bnb_discount) / bnb_quote_price` in BNB. If BNB is short, fall back to the normal asset. Amounts are rounded down to 8 decimals. The `bnb_quote_price` is the BNB price in this symbol's quote asset.

**Test fixtures** (`fixtures.py`): BTCUSDT (tick 0.01, min price 0.01, max 1000000; step 0.00001, min qty 0.00001, max 9000; market lot step 0 so LOT_SIZE applies; min notional 5 applied to market, max notional 9000000 not applied to market; all spot types allowed, OCO and OTO allowed). Also ETHBTC (tick 0.00001, step 0.0001, min notional 0.0001) and BNBUSDT (tick 0.1, step 0.001, min notional 5). The values are close to Binance's at the time of writing; F08 loads the real ones.

## Tasks

1. One builder: everything above.

## Acceptance criteria

- **AC1** Every shape rule in the table has a passing test and a failing test (a missing field and a field that is not allowed).
- **AC2** `validate_order` rejects a price off the tick, a quantity off the step, a quantity below the minimum, a notional below 5 USDT (limit and market), and a disallowed order type, each with the right `ErrorCode`, the Binance code and a hint that contains the nearest valid value. Valid orders pass.
- **AC3** `round_price`, `round_qty`, `qty_for_quote` and `qty_for_percent` give exact results for BTCUSDT and ETHBTC, including values just below a step.
- **AC4** `commission` gives the right amount and asset for a buy, a sell, maker and taker, with BNB (25% off, in BNB) and with BNB short (falls back).
- **AC5** No `float` arithmetic in `rules.py` or `fees.py`. The architecture test still passes. Pyright strict reports 0 errors on `domain/`.
- **AC6** `str(DomainError)` is the Binance-style message, and the `ErrorInfo` carries code, hint and `binance_code`.

## Test plan

Unit tests only, with the fixtures. Table-driven tests (`pytest.mark.parametrize`) for the shape rules and filters.

## Progress

- 2026-12-07: spec written. Builder started (in parallel with F02, separate files).

## Result

**Finished:** 2026-12-07.

**How to test it:**

```
uv run pytest backend/tests/domain backend/tests/test_architecture.py
uv run pyright backend/src/papertrading/domain
```

**How it was tested:**

- 133 builder tests (table-driven): AC1 43, AC2 32, AC3 30, AC4 17, AC5 2, AC6 7.
- 14 tester tests (`test_f03_tester.py`) for the boundaries: notional of exactly 5 against 4.99999, market `quote_order_qty` at 5 and 4.99, the STOP_LOSS notional using the reference price, the STOP_LOSS_LIMIT notional using the limit price, BNB balance exact against one satoshi short, and others.
- The tester also probed by hand every case in the spec, including the hint values (`64123.45 (down) or 64123.46 (up)`, `increase quantity to at least 0.00013`).
- Lead review of `rules.py` and `fees.py`.
- Fixes after testing: float amounts in `OrderRequest` now raise `order_shape` instead of a raw `TypeError`, and hints drop trailing zeros (`10`, not `10.0000`). A regression test was added.

**Known limits and notes:**

- `ErrorCode` members are UPPER_CASE with lowercase values.
- STOP_LOSS and TAKE_PROFIT notionals are checked like market orders.
- `would_take` and `insufficient_balance` errors are defined here but raised by F05 and F06.
- The fixture filter values are close to Binance's; F08 loads the real ones.
