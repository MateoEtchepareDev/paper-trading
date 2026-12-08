"""The built-in driver's rules (F32, agent-mode.md sections 4 and 9): the agent tool set, the
briefing budget, the caps and the failure count. Pure Python; the runner does the I/O."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from papertrading.domain.agent.journal import SUPERVISE_ACTIONS

PROMPT_VERSION = "v1"
MAX_TOOL_CALLS = 6
DEFAULT_WAKE_TIMEOUT_S = 180
MIN_WAKE_TIMEOUT_S = 30
MAX_WAKE_TIMEOUT_S = 600
DEFAULT_CALL_CAP = 100
DEFAULT_TOKEN_CAP = 1_500_000
PROMPT_RESERVE_TOKENS = 6_000
MAX_BRIEFING_TOKENS = 4_000
MIN_BRIEFING_TOKENS = 300
REPLY_TOKENS = 1_024
FAILURES_BEFORE_PAUSE = 3
FAILURE_CODES = (
    "model_unreachable",
    "model_timeout",
    "model_bad_reply",
    "model_refused",
    "timeout",
)
REMINDER = "End the wake with decide(action, reasoning, confidence, next_check)."
DETAILS = ("candles", "book", "trades", "orders")


def briefing_tokens(context: int) -> int:
    """The briefing's share of the context: the context less the prompt, tools and answer, at
    most 4000 tokens and at least 300."""
    return max(MIN_BRIEFING_TOKENS, min(MAX_BRIEFING_TOKENS, context - PROMPT_RESERVE_TOKENS))


def caps_hit(calls: int, tokens: int, call_cap: int, token_cap: int) -> bool:
    return calls >= call_cap or tokens >= token_cap


def failures_in_a_row(reasons: Sequence[str]) -> int:
    """Consecutive model failures, newest first, up to the first decision or other row."""
    count = 0
    for reason in reasons:
        if reason not in FAILURE_CODES:
            break
        count += 1
    return count


def _object(properties: Mapping[str, Any], required: Sequence[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(required),
        "additionalProperties": False,
    }


_TEXT = {"type": "string"}
_NUMBER = {"type": "string", "description": "a decimal number, for example 0.001"}

AGENT_TOOLS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    (
        "get_briefing",
        "The session briefing: your account, positions, limits left, what happened since the "
        "last wake, your last decisions, then the market. detail returns one section in full.",
        _object({"detail": {"type": "string", "enum": list(DETAILS)}}, []),
    ),
    (
        "place_order",
        "Place an order on one of your symbols. type: market, limit, stop_loss or "
        "stop_loss_limit. Give quantity (base) or quote (spend), and price or stop as the type "
        "needs.",
        _object(
            {
                "symbol": _TEXT,
                "side": {"type": "string", "enum": ["buy", "sell"]},
                "type": {
                    "type": "string",
                    "enum": ["market", "limit", "stop_loss", "stop_loss_limit"],
                },
                "quantity": _NUMBER,
                "quote": _NUMBER,
                "price": _NUMBER,
                "stop": _NUMBER,
            },
            ["symbol", "side", "type"],
        ),
    ),
    (
        "cancel_order",
        "Cancel one of your open orders by its order_id.",
        _object({"order_id": {"type": "integer"}}, ["order_id"]),
    ),
    (
        "get_orders",
        "Your open or closed orders, newest first.",
        _object({"status": {"type": "string", "enum": ["open", "closed"]}}, []),
    ),
    (
        "decide",
        "Record the decision that ends this wake. Call it once, last.",
        _object(
            {
                "action": {"type": "string", "enum": ["buy", "sell", "hold", "cancel", "adjust"]},
                "reasoning": {"type": "string", "description": "2 to 4 short sentences"},
                "confidence": {"type": "string", "description": "a number from 0 to 1"},
                "next_check": {"type": "string"},
            },
            ["action", "reasoning"],
        ),
    ),
)
TOOL_NAMES = frozenset(name for name, _, _ in AGENT_TOOLS)


@dataclass(frozen=True, slots=True)
class CallNote:
    """A tool call for the journal: its name, short arguments and the result code."""

    name: str
    arguments: str
    result: str

    def as_dict(self) -> dict[str, str]:
        return {"name": self.name, "arguments": self.arguments, "result": self.result}


def short_arguments(arguments: Mapping[str, Any], limit: int = 120) -> str:
    text = ", ".join(f"{k}={v}" for k, v in arguments.items())
    return text if len(text) <= limit else text[: limit - 3] + "..."


SUPERVISE_PROMPT_VERSION = "supervise_v1"

SUPERVISE_TOOLS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    (
        "get_briefing",
        "The session briefing: the allowed strategies with their backtests and ranges, your "
        "child runs, the session limits and equity, what happened since the last wake, your "
        "last decisions, then the market. detail returns one market section in full.",
        _object({"detail": {"type": "string", "enum": list(DETAILS)}}, []),
    ),
    (
        "get_children",
        "Your child runs: run_id, strategy, parameters, age, P&L, drawdown and whether each can "
        "be stopped yet.",
        _object({}, []),
    ),
    (
        "start_child",
        "Start one allowed strategy as a child run on one of your symbols. strategy names an "
        "allowed strategy, as name or name@version; version is optional when it is the only "
        "version allowed. params holds values inside its ranges (others stay at the defaults); "
        "quote is the amount of the quote currency (USDT) the child trades with, taken from your "
        "free balance: at least the symbol's minimum order value, usually a large part of the "
        "free balance. stop_loss_pct and take_profit_pct are optional percents (3 means 3%).",
        _object(
            {
                "strategy": _TEXT,
                "version": {"type": "integer"},
                "symbol": _TEXT,
                "params": {"type": "object"},
                "quote": _NUMBER,
                "stop_loss_pct": _NUMBER,
                "take_profit_pct": _NUMBER,
            },
            ["strategy", "quote"],
        ),
    ),
    (
        "stop_child",
        "Stop one of your child runs by run_id. close=true sells its base first. A child can be "
        "stopped only after the minimum run time; its own risk stops are not limited.",
        _object(
            {"run_id": _TEXT, "close": {"type": "boolean"}},
            ["run_id"],
        ),
    ),
    (
        "get_backtest",
        "The qualifying backtest of one allowed strategy: return, drawdown, Sharpe, trades and "
        "period.",
        _object({"strategy": _TEXT, "version": {"type": "integer"}}, ["strategy", "version"]),
    ),
    (
        "decide",
        "Record the decision that ends this wake. Call it once, last.",
        _object(
            {
                "action": {"type": "string", "enum": list(SUPERVISE_ACTIONS)},
                "reasoning": {"type": "string", "description": "2 to 4 short sentences"},
                "confidence": {"type": "string", "description": "a number from 0 to 1"},
                "next_check": {"type": "string"},
            },
            ["action", "reasoning"],
        ),
    ),
)
SUPERVISE_TOOL_NAMES = frozenset(name for name, _, _ in SUPERVISE_TOOLS)
