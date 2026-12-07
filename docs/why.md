# Why use our platform

Status: draft. The reasons below are hypotheses, not validated with users.

## What people say about similar tools

| Pain point | Evidence | Source |
|------------|----------|--------|
| Live results differ from backtests | Freqtrade users report different trade counts and late entries. Older threads. | [issue 4976](https://github.com/freqtrade/freqtrade/issues/4976), [issue 8518](https://github.com/freqtrade/freqtrade/issues/8518) |
| AI-written backtests can cheat by accident | Look-ahead bias; results need independent checks. | [QuantVPS guide](https://www.quantvps.com/blog/algorithmic-trading-with-llm) |
| LLMs may remember past prices | Backtests of LLM strategies can be inflated by memorization. | [arXiv 2505.07078](https://arxiv.org/pdf/2505.07078) |
| Many AI iterations inflate the best result | The more variations tried, the luckier the winner looks. | [arXiv 2608.27734](https://arxiv.org/pdf/2608.27734) |
| Slow or memory-limited backtests | QuantConnect: slow startup, large tests can stall. Second-hand. | [NewTrading review](https://www.newtrading.io/quantconnect-review/) |
| Paid access | Jesse paper and live trading need a paid plan, per a third-party comparison. | [comparison](https://python.financial/comparisons/freqtrade-vs-jesse/) |
| Paper trading reliability | One TradingView reviewer: paper chart stopped updating on a free account. | [Trustpilot](https://au.trustpilot.com/review/tradingview.com) |

## Reasons to use our platform

The platform is **AI-first**: the LLM is the main user (see [requirements.md](requirements.md)).

1. **One sentence to a tested strategy:** the LLM writes, runs and improves it through MCP.
2. **Honest results:** no look-ahead, a count of how many variations were tried, and optional hidden validation data.
3. **Same code in backtest and live:** fewer surprises, although live fills will still differ.
4. **Local and private:** your strategies stay on your machine (the LLM you use still sees them).
5. **Free and simple:** one command, no accounts, no paid tier.
6. **Crypto and traditional backtests in one place.**

## Reasons people would not

- QuantConnect, Freqtrade and others are mature, and several already have MCP servers.
- No real-money trading.
- Free traditional market data is limited and may omit delisted companies, which inflates results.

## Main bet

Others let an AI run backtests. We aim to make the results **hard to fool**. Reasons 1, 4 and 5 are not unique on their own.

## Limits of this research

Based on web search summaries of reviews, blogs, GitHub issues and papers. Little direct Reddit or Hacker News opinion, and nothing useful on Composer.
