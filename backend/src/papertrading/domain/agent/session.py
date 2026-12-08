"""Agent sessions (F31): states, pause reasons, the rules for who may resume, and the checks on
the start request. Pure Python."""

from collections.abc import Sequence
from enum import StrEnum

from papertrading.domain.errors import DomainError, ErrorInfo, shape_error

TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h", "1d")
DEFAULT_TIMEFRAME = "15m"
MAX_SYMBOLS = 3
MAX_INSTRUCTIONS = 2_000
DAY_MS = 86_400_000
SILENT_WARN = 3  # due wake-ups without a decision before the warning
SILENT_PAUSE = 6  # due wake-ups without a decision before the pause
PERSON = "person"
LLM = "llm"
KIND_TRADE = "trade"
KIND_SUPERVISE = "supervise"
KINDS = (KIND_TRADE, KIND_SUPERVISE)
SUPERVISE_TIMEFRAME = "4h"


class Status(StrEnum):
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    FAILED = "failed"


class PauseReason(StrEnum):
    PERSON = "person"
    LLM = "llm"
    DAILY_LOSS = "daily_loss"
    LIMIT_HITS = "limit_hits"
    DRIVER_SILENT = "driver_silent"
    CAPS = "caps"
    MODEL_FAILURES = "model_failures"
    TOTAL_LOSS = "total_loss"


DRIVER_EXTERNAL = "external"
DRIVER_BUILTIN = "builtin"
DRIVER_REBALANCE = "bot.rebalance"  # F21: a deterministic driver, no model
DRIVERS = (DRIVER_EXTERNAL, DRIVER_BUILTIN, DRIVER_REBALANCE)
REBALANCE_MAX_SYMBOLS = 10


def check_kind(kind: str) -> str:
    if kind not in KINDS:
        raise shape_error("kind", f"kind must be one of {', '.join(KINDS)}")
    return kind


def new_agent_id(token: str) -> str:
    """`A-` and 8 hex characters."""
    return f"A-{token[:8]}"


def check_symbols(symbols: Sequence[str], maximum: int = MAX_SYMBOLS) -> tuple[str, ...]:
    cleaned = list(dict.fromkeys(s.strip().upper() for s in symbols if s.strip()))
    if not 1 <= len(cleaned) <= maximum:
        raise shape_error("symbols", f"give 1 to {maximum} spot symbols, for example BTCUSDT")
    return tuple(cleaned)


def check_timeframe(timeframe: str) -> str:
    if timeframe not in TIMEFRAMES:
        raise shape_error("timeframe", f"timeframe must be one of {', '.join(TIMEFRAMES)}")
    return timeframe


def check_instructions(text: str | None) -> str | None:
    if text is None:
        return None
    if len(text) > MAX_INSTRUCTIONS:
        raise DomainError(
            ErrorInfo(
                code="instructions_too_long",
                message=f"instructions have {len(text)} characters; "
                f"the limit is {MAX_INSTRUCTIONS}.",
                hint="shorten the instructions to at most 2000 characters",
                location="instructions",
            )
        )
    return text


def next_utc_midnight(now: int) -> int:
    return (now // DAY_MS + 1) * DAY_MS


def utc_day_start(now: int) -> int:
    return now // DAY_MS * DAY_MS


def may_resume(reason: str, by: str) -> bool:
    """The person can resume any session. The LLM resumes only its own pauses and the silent
    driver pause. A daily-loss pause ends by itself at 00:00 UTC."""
    if by == PERSON:
        return True
    return by == LLM and reason in (
        PauseReason.LLM,
        PauseReason.DRIVER_SILENT,
        PauseReason.MODEL_FAILURES,
    )


def resume_refusal(reason: str, by: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="agent_resume_refused",
            message=f"A session paused for {reason} cannot be resumed by {by}.",
            hint="ask the person to resume it, or wait for the pause to end"
            if reason != PauseReason.DAILY_LOSS
            else "a daily-loss pause ends by itself at 00:00 UTC",
            location="action",
        )
    )
