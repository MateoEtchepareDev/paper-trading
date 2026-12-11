# Binance parity

Status: draft. Extends [requirements.md](requirements.md) (R17 to R22).

## Goal

A trader practises here, with an LLM or by hand, then moves to Binance and finds the same sections, order types, settings and rules. Results here should be close to what the same actions would give on Binance.

The app stays a personal, local tool for one trader and their own LLM. It copies **how Binance trading works**, not its brand: no Binance name, logo or colours in the UI. Binance is named only as a data source and as a preset ("Binance spot fees").

## Sections

| Binance section | Ours | Phase | Notes |
|-----------------|------|-------|-------|
| Markets | **Markets** | 1 | Symbols with price, 24h change, 24h volume, favourites, search. Spot and USDⓈ-M futures. |
| Spot trading | **Spot** | 1 | Chart, order book, recent trades, order form, and tabs for open orders, order history and trade history. |
| USDⓈ-M futures | **Futures** | 2 | Same layout plus leverage, margin mode, position mode, positions tab, mark price, funding and liquidation price. |
| Margin (cross and isolated) | **Margin** | 3 | Borrowing, interest and margin level. |
| Trading bots | **Bots** | 1 to 2 | Spot Grid, Spot DCA, Rebalancing (1). Futures Grid, TWAP and VP (2). Funding arbitrage (3). Plus **Custom**: a strategy written by the LLM. |
| Wallet | **Wallet** | 1 | Spot and futures wallets (margin in phase 3), transfers between them, virtual top-up and reset. |
| Orders | **Orders** | 1 | Open orders, order history, trade history, transaction history (fees, funding, transfers, realised P&L). |
| Price alerts | **Alerts** | 1 | Price alerts plus run events (R16). |
| Settings | **Settings** | 1 | Fee preset and fee tier, BNB fee discount, default leverage and modes, order confirmations, theme, language. |
| Demo trading | the whole app | — | Everything is virtual money. |
| Not on Binance | **Strategies, Backtest, Experiments, Data** | 1 | The LLM-first part: write, test, compare and validate strategies. |

**Left out:** Earn, Launchpool, airdrops, copy trading, P2P, Pay, NFT, Convert (a market order does the same), deposits and withdrawals (replaced by virtual top-up), KYC and real-money trading.

## Who trades

The person (in the web app) and the LLM (through MCP) use the **same order API and the same wallets**. Every order records its source: `manual`, `llm`, or the bot or strategy id. Bots and custom strategies **reserve funds from the wallet** when they start and return them when they stop, as Binance bots do. Backtests use their own virtual capital and never touch the wallet.

## Order types

| Order | Spot | Futures | Phase |
|-------|------|---------|-------|
| Market, Limit | ✓ | ✓ | 1 |
| Limit Maker / Post Only | ✓ | ✓ | 1 |
| Stop-Limit, Stop-Market | ✓ | ✓ | 1 |
| Take-Profit Limit, Take-Profit Market | — | ✓ | 2 |
| Trailing Stop (callback %) | ✓ | ✓ | 1 |
| OCO (one cancels the other) | ✓ | — | 1 |
| OTO, OTOCO (one triggers another, or an OCO pair) | ✓ | — | 2 |
| TP/SL attached to an order or a position | — | ✓ | 2 |

Order options:

- **Time in force:** GTC, IOC, FOK, GTX (post only). GTD in phase 2.
- **Reduce-only** (futures).
- **Trigger price type:** last price or mark price (futures).
- **Size:** by quantity, by total in the quote asset, or by % of the available balance.

## Rules copied from Binance

- **Symbol filters:** tick size, step size, minimum and maximum quantity, minimum order value (notional). Taken from the exchange's market info through CCXT. Orders that break them are rejected with the same reason Binance gives.
- **Fees:** maker and taker rates per market, the user's fee tier, and the BNB discount. The defaults come from CCXT and the user can edit them. The **commission asset** follows Binance's rules (in the received asset, or in BNB when the discount is on).
- **Futures:** leverage per symbol, cross or isolated margin, one-way or hedge mode, initial and maintenance margin from the leverage brackets, **liquidation at mark price**, and **funding** every funding interval at the real historical rate.
- **Balances:** free and locked amounts per asset. Funds in open orders are locked.

## Fills

| Where | How orders fill |
|-------|-----------------|
| Backtest | From candles: next open for market orders, strict limit fills, stops and trailing stops checked against the high and low, and the bar magnifier when enabled (R3). Funding and mark price come from history. |
| Bar replay (web and MCP, not on Binance) | From stored candles, revealed one bar at a time. The same matcher as a backtest, on a virtual replay wallet. An order placed on bar k first fills on bar k+1. |
| Live (spot, futures, bots, strategies) | From the **live public order book and trades**. Market orders fill against the order book levels at that moment. Resting limit orders fill when the market trades through their price. Stops trigger on last or mark price. |

Limits that must be stated in the guide and the UI: our orders do not move the real market, and queue position for limit orders is not known, so fills are slightly optimistic. Fees, rejects, funding and liquidations should match Binance.

## Data needed

- Public spot and USDⓈ-M futures market info (filters, fees, leverage brackets).
- Live ticker, order book and trades through CCXT websockets.
- Historical candles, **mark price candles** and **funding rate history** for futures backtests.

All of these are public endpoints with no API key.

## Decisions

1. **Build order:** the exchange model first, then the LLM backtest flow, then live trading with the Spot page. See [design.md](design.md#8-build-order).
2. **Binance is the only target.** No other exchanges' rules are planned.
3. **MCP:** each section has its own tools. See [design.md](design.md#10-mcp-tools).
4. **Order book depth:** show and use 20 levels.

Sources used for the order types and bots: [Binance spot order types](https://www.binance.com/en/support/faq/detail/8a2973eef1de429dbfad38ab878aa3eb), [Binance futures order types](https://www.binance.com/en/support/faq/360033779452), [Binance API definitions](https://developers.binance.com/docs/derivatives/usds-margined-futures/common-definition), [Binance trading bots](https://www.binance.com/en/support/faq/f0c2bd5bc16c40b9998d22549e91cd1c). Check again before building, as Binance changes them.
