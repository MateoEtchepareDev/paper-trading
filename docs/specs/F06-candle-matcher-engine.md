# F06 Candle matcher and engine

Status: todo. Requirements: R3, R4. Depends on F03 and F05.

## Goal

Decide when and at what price orders fill during a backtest, using only candles and with no look-ahead, and run the backtest loop that feeds candles to a strategy and its orders to the account. Pure domain code. The async loop with the sandbox comes in F10. Here the strategy is any Python callable, for tests.

## Rules (backtest fills from candles)

The strategy sees candle N only after it closes. Orders it returns are placed at candle N's close (`ref_price` = close) and can fill from candle N+1 on. This holds for every order type.

For each pending order, checked on the next candle:

| Order | Fills when | Price | Maker/taker |
|-------|------------|-------|-------------|
| MARKET | at the next open | open, plus slippage against us | taker |
| LIMIT, marketable at the open (BUY price ≥ open, SELL price ≤ open) | at the open | open (better than or equal to the limit) | taker |
| LIMIT, resting | **strictly through**: BUY when low < price, SELL when high > price | the limit price | maker |
| LIMIT_MAKER | resting as above; if marketable at placement (against the close ± half spread), rejected with `would_take` | the limit price | maker |
| SELL STOP_LOSS, BUY TAKE_PROFIT (price falling to the stop) | low ≤ stop | see below | taker |
| SELL TAKE_PROFIT, BUY STOP_LOSS (price rising to the stop) | high ≥ stop | see below | taker |
| *_LIMIT variants | trigger as above, then the order becomes a resting LIMIT at `price` | as LIMIT; it can fill on the trigger candle only if that candle is also strictly through the limit | maker |

- **Trigger price:** if the open is already beyond the stop, fill at the open (a gap). Otherwise fill at the stop price. Slippage applies in both cases.
- **Trailing stops** (`trailing_delta` in bips): active from placement if there is no `stop_price`, otherwise from when the stop price is reached. A SELL trailing stop tracks the highest price since activation and triggers when the price falls `delta` below it; a BUY tracks the lowest price and triggers when it rises `delta` above it. Inside one candle the worse order is assumed: first check the trigger against the previous extreme with the candle's adverse side (low for SELL, high for BUY), then update the extreme with the favourable side.
- **Ambiguous candle:** when two orders of the same OCO, or a stop and a target of the same position, can both trigger in one candle, assume the **worse** outcome (the stop) and count the candle in `ambiguous_candles`. The bar magnifier (F23) will resolve these.
- **Time in force:** IOC and FOK are checked only at the first opportunity (the next open). IOC fills what it can and expires the rest. FOK fills fully or expires. GTC rests.
- **Volume cap** (optional, `max_volume_pct`, default off): a fill on one candle is at most this % of the candle's volume. The rest stays open (GTC) or expires (IOC). FOK expires unless it fills fully.
- **Slippage:** `slippage_bps` (default 2) on taker fills only, against us. BUY pays `price * (1 + bps/10000)`, SELL gets `price * (1 - bps/10000)`. Fill prices are not rounded to the tick (Binance's average fill prices are not either).
- **Order of processing on a candle:** market and marketable orders at the open, then triggers and resting limits. Several orders are processed in order id order. An OCO sibling is expired as soon as one leg fills or triggers (F05).

## Files

```
backend/src/papertrading/domain/exchange/candle_matcher.py
backend/src/papertrading/domain/engine/__init__.py
backend/src/papertrading/domain/engine/settings.py    # BacktestSettings
backend/src/papertrading/domain/engine/step.py        # Engine: one candle
backend/src/papertrading/domain/engine/backtest.py    # run_backtest for in-process strategies
backend/tests/domain/test_candle_matcher.py
backend/tests/domain/test_engine.py
```

## Interfaces

```python
@dataclass(frozen=True) class BacktestSettings:
    symbol: str; initial_balances: Mapping[str, Decimal]; fees: FeeSchedule = FeeSchedule()
    slippage_bps: Decimal = Decimal("2"); half_spread_bps: Decimal = Decimal("0")
    max_volume_pct: Decimal | None = None

class CandleMatcher:
    def __init__(self, account: Account, settings: BacktestSettings) -> None
    def on_candle(self, candle: Candle) -> list[Fill]     # processes all open orders of the symbol
    ambiguous_candles: int

@dataclass(frozen=True) class PortfolioView:      # what the strategy sees, after candle N closes
    time: int; quote_free: Decimal; base_total: Decimal; equity: Decimal
    open_orders: list[Order]; new_fills: list[Fill]; rejected: list[ErrorInfo]

@dataclass(frozen=True) class EquityPoint: time: int; equity: Decimal

class Engine:
    def __init__(self, settings: BacktestSettings, symbols: Mapping[str, SymbolInfo]) -> None
    def process(self, candle: Candle) -> PortfolioView    # match on this candle, then value at its close
    def submit(self, intents: Sequence[Mapping[str, object]], candle: Candle) -> list[Order]
    def cancel(self, order_id: int, candle: Candle) -> None
    account: Account; equity_curve: list[EquityPoint]; rejected_count: int

def run_backtest(candles: Sequence[Candle], settings: BacktestSettings,
                 symbols: Mapping[str, SymbolInfo],
                 strategy: Callable[[Candle, PortfolioView], Sequence[Mapping[str, object]]]
                 ) -> BacktestResult
@dataclass(frozen=True) class BacktestResult:
    orders: list[Order]; fills: list[Fill]; equity_curve: list[EquityPoint]
    rejected: list[ErrorInfo]; ambiguous_candles: int; final_balances: list[Balance]
```

- **Intents** are dicts with `OrderRequest` field names and Binance enum values (`{"side": "BUY", "type": "LIMIT", "quantity": "0.01", "price": "64000", "time_in_force": "GTC"}`). Numbers can be strings or numbers and are converted with `Decimal(str(x))`. An intent can also be `{"cancel": <order_id>}`. Invalid intents never crash the run: the `DomainError` is recorded in `rejected`, shown to the strategy on the next candle, and counted.
- **Equity** is valued at each candle's close, in the quote asset: quote total + base total × close. (BNB is not valued in F06; with `use_bnb` and no BNB price, commission falls back to the normal asset.)
- `run_backtest` loop: for each candle: `view = engine.process(candle)`, then `intents = strategy(candle, view)`, then `engine.submit(intents, candle)`. Orders still open at the end stay open (they are reported, not cancelled).

## Tasks

1. One builder: everything above.

## Acceptance criteria

- **AC1 No look-ahead:** an order submitted after candle N never fills on candle N. A test strategy that tries to buy at candle N's low with a limit order fills only if a later candle trades strictly below it.
- **AC2** Each row of the rules table has a test with hand-worked fill prices, maker/taker flags and fees, including the gap-through-stop case and strict-through (a low equal to the limit does not fill).
- **AC3** Trailing stops (SELL and BUY, with and without an activation `stop_price`) trigger at the hand-worked candle and price, with the worse intra-candle order.
- **AC4** An OCO whose two legs are both inside one candle fills the stop leg, expires the other, and counts one ambiguous candle.
- **AC5** IOC, FOK and GTC with and without the volume cap behave as described.
- **AC6** Invalid intents (bad shape, filter failure, insufficient balance) are recorded in `rejected` with their error codes, appear in the next `PortfolioView`, and the run continues.
- **AC7** A buy-and-hold strategy over 1,000 generated candles ends with equity equal to the hand-calculated value (fee and slippage included). A seeded random strategy over 1,000 candles keeps the F05 locked-funds invariant on every candle.
- **AC8** All gates are clean, and pyright strict passes on `domain/`.

## Test plan

Unit tests with small hand-built candle lists for AC1–AC6. Generated candles (seeded random walk) for AC7.

## Progress

- 2026-12-07: spec written. Built (30 tests; 352 domain tests pass). Lead decisions on the builder's questions: a marketable limit fills at the open with slippage, capped at the limit price; market and triggered stop orders never rest; quote-sized market buys are sized from the fill price. The model now allows `stop_price` + `trailing_delta` together (Binance's activation price; the F03 test was updated). Known limit: a quantity-sized market buy that gaps more than 5% above the reference is expired, even with free funds. Tester started.

## Result

_Not finished._
