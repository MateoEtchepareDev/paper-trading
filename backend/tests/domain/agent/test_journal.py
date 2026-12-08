"""F31 decision journal input rules."""

from decimal import Decimal

import pytest

from papertrading.domain.agent.journal import MAX_REASONING, check_decision
from papertrading.domain.errors import DomainError


def test_reasoning_of_600_characters_passes_and_601_is_refused_with_a_hint() -> None:
    ok = check_decision("hold", "r" * MAX_REASONING, None, None, None, None, None)
    assert ok.reasoning == "r" * 600
    with pytest.raises(DomainError) as exc:
        check_decision("hold", "r" * 601, None, None, None, None, None)
    assert exc.value.info.hint


def test_confidence_must_be_between_zero_and_one() -> None:
    assert check_decision("buy", "x", "0", None, None, None, None).confidence == Decimal("0")
    assert check_decision("buy", "x", "1", None, None, None, None).confidence == Decimal("1")
    with pytest.raises(DomainError):
        check_decision("buy", "x", "1.01", None, None, None, None)


def test_only_known_actions_are_accepted() -> None:
    for action in ("buy", "sell", "hold", "cancel", "adjust"):
        check_decision(action, "x", None, None, None, None, None)
    with pytest.raises(DomainError):
        check_decision("short", "x", None, None, None, None, None)
