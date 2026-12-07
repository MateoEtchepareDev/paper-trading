# Feature status

Updated by the lead at the end of each loop (see [development.md](development.md)). Order follows the [build order](design.md#8-build-order).

| # | Feature | Requirements | Status | Spec | Finished |
|---|---------|--------------|--------|------|----------|
| F01 | Project setup: uv backend, folders, pytest, Ruff, Pyright, Compose skeleton | R12 | **done** | [F01](specs/F01-project-setup.md) | 2026-12-07 |
| F02 | Sandbox socket and speed prototype | R10 | **done** | [F02](specs/F02-sandbox-socket.md) | 2026-12-07 |
| F03 | Domain models, typed errors, exchange rules and fees (spot) | R3, R4, R9, R17 | **done** | [F03](specs/F03-domain-models-rules.md) | 2026-12-07 |
| F04 | _Merged into F03_ | | — | | |
| F05 | Account: order lifecycle, wallets, reservations (spot) | R4, R17, R19 | in progress | [F05](specs/F05-account-wallet.md) | |
| F06 | Candle matcher and engine (backtest loop) | R3, R4 | todo | [F06](specs/F06-candle-matcher-engine.md) | |
| F07 | Metrics | R5 | todo | | |
| F08 | Market data: CCXT and Parquet store | R1 | todo | | |
| F09 | Strategy SDK, sandbox runner and strategy guide | R2, R10 | todo | | |
| F10 | Backtest use case and MCP server, end to end | R8, R9 | todo | | |
| F11 | Run history, search and compare | R6 | todo | | |
| F12 | Overfitting guard, holdout, significance | R11 | todo | | |
| F13 | REST API and host/origin security | R7 | todo | | |
| F14 | Live order book stream and matcher | R20 | todo | | |
| F15 | Paper orders and wallets through MCP and REST | R18, R19 | todo | | |
| F16 | Live strategies, recovery and risk stops | R13 | todo | | |
| F17 | Events and alerts | R16 | todo | | |
| F18 | Web app setup: React, i18n, themes | R14 | todo | | |
| F19 | Web: Markets, Spot, Wallet, Orders, Alerts, Settings | R14, R17, R18 | todo | | |
| F20 | Web: Strategies, Runs, Run detail, Compare, Live, Data | R14 | todo | | |
| F21 | Bots: Spot Grid, DCA, Rebalancing | R22 | todo | | |
| F22 | Parameter sweeps | R15 | todo | | |
| F23 | Bar magnifier | R3 | todo | | |
| F24 | Traditional markets (yfinance) | R1 | todo | | |
| F25 | USDⓈ-M futures | R21 | todo | | |
| F26 | OTO, OTOCO, take-profit orders, Futures Grid, TWAP, VP | R17, R22 | todo | | |
| F27 | Bar replay | R14 | todo | | |
| F28 | Margin and funding arbitrage | R17, R22 | todo | | |
| F29 | Docker packaging, README and clean-install test | R12 | todo | | |

## Finished features

Each entry: date, how to test it, how it was tested, known limits.

- **F01 Project setup** (2026-12-07): `uv sync`, `uv run pytest`, `uv run python -m papertrading` then `/health`. Tested by 9 unit tests, all gates, probe files for the architecture rule, and `docker compose build`. Details in the [spec](specs/F01-project-setup.md#result).
- **F02 Sandbox socket** (2026-12-07): `uv run pytest -m docker` and the benchmark. 3,313 to 3,533 candles per second in Docker (target 2,000). 47 tests, plus manual protocol abuse and `docker inspect`. [Details](specs/F02-sandbox-socket.md#result).
- **F03 Domain models and rules** (2026-12-07): `uv run pytest backend/tests/domain`. 148 tests, plus manual probes of every filter, the rounding and the BNB fees. [Details](specs/F03-domain-models-rules.md#result).
