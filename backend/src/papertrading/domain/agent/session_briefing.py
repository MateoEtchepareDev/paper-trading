"""The session block of `get_briefing(agent_id)` (F31): header, account, positions, the limits
line, what happened since the last wake, and the last decisions. Pure text; the numbers are the
same ones get_agent reports."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from papertrading.domain.errors import fmt_decimal

DECISION_CHARS = 100
COMPACT_DECISION_CHARS = 60
LAST_DECISIONS = 3


@dataclass(frozen=True, slots=True)
class PositionLine:
    symbol: str
    quantity: Decimal
    avg_entry: Decimal | None
    unrealised: Decimal | None
    side: str | None = None  # F25 futures: LONG or SHORT; None for a spot holding
    mark: Decimal | None = None
    liquidation: Decimal | None = None
    margin_ratio: Decimal | None = None


@dataclass(frozen=True, slots=True)
class DecisionLine:
    time: int
    action: str
    reasoning: str


@dataclass(frozen=True, slots=True)
class SessionFacts:
    agent_id: str
    wake: int
    status: str
    as_of: str
    timeframe: str
    symbols: tuple[str, ...]
    cash: Decimal
    equity: Decimal
    start_equity: Decimal
    positions: Sequence[PositionLine]
    orders_left: int
    orders_per_hour: int
    loss_left: Decimal
    position_used_pct: Decimal
    max_position_pct: Decimal
    since_wake: Sequence[str]
    decisions: Sequence[DecisionLine]
    pause_reason: str | None = None
    supervisor_lines: Sequence[str] = ()  # the allowed strategies and the children (F33)


def _money(value: Decimal) -> str:
    return fmt_decimal(value.quantize(Decimal("0.01")))


def _position(line: PositionLine) -> str:
    entry = "-" if line.avg_entry is None else fmt_decimal(line.avg_entry)
    pnl = "-" if line.unrealised is None else _money(line.unrealised)
    if line.side is None:
        return f"  {line.symbol} {fmt_decimal(line.quantity)} avg {entry} unrealised {pnl}"
    mark = "-" if line.mark is None else fmt_decimal(line.mark)
    liquidation = "-" if line.liquidation is None else fmt_decimal(line.liquidation)
    ratio = "-" if line.margin_ratio is None else _percent(line.margin_ratio)
    return (
        f"  {line.symbol} {line.side} {fmt_decimal(abs(line.quantity))} avg {entry} "
        f"mark {mark} liq {liquidation} margin ratio {ratio} unrealised {pnl}"
    )


def _percent(ratio: Decimal) -> str:
    return fmt_decimal((ratio * 100).quantize(Decimal("0.1"))) + "%"


def _decision(line: DecisionLine, chars: int) -> str:
    text = line.reasoning[:chars]
    return f"  {line.action}: {text}"


# The block shrinks in this order when the budget is tight: decisions cut to 60 characters, then
# fewer decisions, then no since-last-wake lines. The account and limits lines are never cut.
VARIANTS: tuple[tuple[int, int, bool], ...] = (
    (LAST_DECISIONS, DECISION_CHARS, True),
    (LAST_DECISIONS, COMPACT_DECISION_CHARS, True),
    (2, COMPACT_DECISION_CHARS, True),
    (1, COMPACT_DECISION_CHARS, True),
    (0, COMPACT_DECISION_CHARS, True),
    (0, COMPACT_DECISION_CHARS, False),
)
MIN_MARKET_CHARS = 200


def session_lines(
    facts: SessionFacts,
    decisions: int = LAST_DECISIONS,
    chars: int = DECISION_CHARS,
    since: bool = True,
) -> list[str]:
    """The block, line by line. The limits line is always present and is never cut."""
    head = f"Agent {facts.agent_id} wake {facts.wake}, {facts.status}"
    if facts.pause_reason is not None:
        head += f" ({facts.pause_reason})"
    pnl = facts.equity - facts.start_equity
    lines = [
        f"{head}, as of {facts.as_of}, wake timeframe {facts.timeframe}, "
        f"symbols {', '.join(facts.symbols)}",
        f"Account: cash {_money(facts.cash)} USDT, equity {_money(facts.equity)} USDT, "
        f"P&L {_money(pnl)} USDT",
    ]
    lines += [_position(p) for p in facts.positions] or ["Positions: none"]
    lines.append(
        f"Limits: orders left this hour {facts.orders_left} of {facts.orders_per_hour}, "
        f"loss left today {_money(facts.loss_left)} USDT, position used "
        f"{fmt_decimal(facts.position_used_pct)}% of {fmt_decimal(facts.max_position_pct)}%"
    )
    lines += list(facts.supervisor_lines)
    if since:
        lines.append("Since last wake:")
        lines += [f"  {item}" for item in facts.since_wake] or ["  nothing"]
    lines.append("Last decisions:")
    recent = list(facts.decisions)[:decisions]
    if not facts.decisions:
        lines.append("  none yet")
    elif not recent:
        lines.append("  cut to fit the budget")
    lines += [_decision(d, chars) for d in recent]
    return lines


def session_block(facts: SessionFacts, limit: int) -> str:
    """The most complete block that leaves room for some market text within `limit` characters;
    the most compact one when none does."""
    block = ""
    for decisions, chars, since in VARIANTS:
        block = "\n".join(session_lines(facts, decisions, chars, since))
        if len(block) + 1 + MIN_MARKET_CHARS <= limit:
            return block
    return block
