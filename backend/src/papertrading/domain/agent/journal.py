"""The decision journal rules (agent-mode.md section 7): what a decision may contain. Pure."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from papertrading.domain.agent.session import KIND_SUPERVISE, KIND_TRADE
from papertrading.domain.errors import DomainError, ErrorInfo, shape_error

ACTIONS = ("buy", "sell", "hold", "cancel", "adjust")
SUPERVISE_ACTIONS = ("start", "stop", "switch", "retune", "hold")
TRIGGERS = ("wake", "event", "manual")
MAX_REASONING = 600
MAX_NEXT_CHECK = 60
MAX_MODEL = 120


@dataclass(frozen=True, slots=True)
class DecisionInput:
    action: str
    reasoning: str
    confidence: Decimal | None
    next_check: str | None
    model: str | None
    tokens_in: int | None
    tokens_out: int | None
    latency_ms: int | None = None
    model_calls: int = 0
    tool_calls: str | None = None


NON_DECISIONS = ("no_decision", "skipped")


def _text(name: str, raw: str | None, limit: int) -> str | None:
    if raw is None or not raw.strip():
        return None
    if len(raw) > limit:
        raise DomainError(
            ErrorInfo(
                code="reasoning_too_long" if name == "reasoning" else "invalid_request",
                message=f"{name} has {len(raw)} characters; the limit is {limit}.",
                hint=f"shorten {name} to at most {limit} characters",
                location=name,
            )
        )
    return raw.strip()


def _confidence(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise shape_error("confidence", "confidence must be a number from 0 to 1") from None
    if not Decimal(0) <= value <= Decimal(1):
        raise shape_error("confidence", "confidence must be from 0 to 1")
    return value


def _tokens(name: str, raw: int | None) -> int | None:
    if raw is not None and raw < 0:
        raise shape_error(name, f"{name} must not be negative")
    return raw


def check_decision(
    action: str,
    reasoning: str,
    confidence: str | None,
    next_check: str | None,
    model: str | None,
    tokens_in: int | None,
    tokens_out: int | None,
    kind: str = KIND_TRADE,
) -> DecisionInput:
    allowed = SUPERVISE_ACTIONS if kind == KIND_SUPERVISE else ACTIONS
    if action not in allowed:
        raise shape_error("action", f"action must be one of {', '.join(allowed)}")
    text = _text("reasoning", reasoning, MAX_REASONING)
    if text is None:
        raise shape_error(
            "reasoning", "give the reasoning for the decision (at most 600 characters)"
        )
    return DecisionInput(
        action=action,
        reasoning=text,
        confidence=_confidence(confidence),
        next_check=_text("next_check", next_check, MAX_NEXT_CHECK),
        model=_text("model", model, MAX_MODEL),
        tokens_in=_tokens("tokens_in", tokens_in),
        tokens_out=_tokens("tokens_out", tokens_out),
    )
