"""F27 cursor rules, pure: reveal, visible, jump_to, the indicators and the limits.

Bars b1 to b5 are hourly, closes 60,000; 60,200; 60,400; 60,600; 60,800. The cursor is the last
revealed bar, so a cursor at b3 has three bars.
"""

import pytest

from papertrading.domain.errors import DomainError
from papertrading.domain.models import Candle
from papertrading.domain.replay.session import (
    MAX_BARS,
    MAX_STEP,
    ReplayCursor,
    count_until,
    indicator_values,
    jump_to,
    parse_indicator,
    reveal,
    visible,
)

HOUR = 3_600_000
T0 = 1_704_067_200_000
CLOSES = (60000.0, 60200.0, 60400.0, 60600.0, 60800.0)
BARS = tuple(Candle(t=T0 + i * HOUR, o=c, h=c, l=c, c=c, v=1.0) for i, c in enumerate(CLOSES))


def cursor_at(revealed: int) -> ReplayCursor:
    return ReplayCursor(BARS, revealed)


def time_of(bar_number: int) -> int:
    return T0 + (bar_number - 1) * HOUR


def test_start_at_b3_shows_three_bars_and_sma3_is_60200() -> None:
    cursor = cursor_at(3)
    shown = visible(cursor, 200)
    assert [bar.c for bar in shown] == [60000.0, 60200.0, 60400.0]
    # (60,000 + 60,200 + 60,400) / 3 = 60,200
    assert indicator_values(shown, ["sma3"]) == {"sma3": 60200.0}


def test_step_one_bar_gives_four_bars_and_sma3_is_60400() -> None:
    cursor = reveal(cursor_at(3), 1)
    assert cursor.revealed == 4
    shown = visible(cursor, 200)
    assert len(shown) == 4
    # (60,200 + 60,400 + 60,600) / 3 = 60,400
    assert indicator_values(visible(cursor, 200), ["sma3"]) == {"sma3": 60400.0}


def test_jump_forward_to_b5_reveals_all_five_bars() -> None:
    cursor = jump_to(cursor_at(3), time_of(5))
    assert cursor.revealed == 5
    assert len(visible(cursor, 200)) == 5


def test_jump_back_to_b2_is_refused_with_replay_rewind() -> None:
    with pytest.raises(DomainError) as refused:
        jump_to(cursor_at(3), time_of(2))
    assert refused.value.info.code == "replay.rewind"


def test_jump_to_the_cursor_itself_changes_nothing() -> None:
    assert jump_to(cursor_at(3), time_of(3)).revealed == 3


def test_bars_with_to_past_the_cursor_stop_at_the_cursor() -> None:
    cursor = cursor_at(3)
    later = time_of(5) + HOUR  # past every bar
    assert len(visible(cursor, 200, until=later)) == 3


def test_bars_with_to_before_the_cursor_stop_at_to() -> None:
    cursor = cursor_at(5)
    # the bars at or before b3 are three
    assert [bar.t for bar in visible(cursor, 200, until=time_of(3))] == [
        time_of(1),
        time_of(2),
        time_of(3),
    ]
    assert count_until(BARS, time_of(3)) == 3


def test_reveal_past_the_end_stops_at_the_last_bar() -> None:
    assert reveal(cursor_at(3), 10).revealed == 5


def test_last_bar_is_none_before_any_reveal() -> None:
    assert cursor_at(0).last is None
    assert cursor_at(0).bars[0].t == T0


def test_limit_shows_only_the_last_bars() -> None:
    shown = visible(cursor_at(5), 2)
    assert [bar.c for bar in shown] == [60600.0, 60800.0]


def test_ema3_at_b3_is_60250() -> None:
    # alpha = 2 / (3 + 1) = 0.5, seeded with 60,000: 60,100 then 0.5 x 60,400 + 0.5 x 60,100
    assert indicator_values(visible(cursor_at(3), 200), ["ema3"]) == {"ema3": 60250.0}


def test_sma_is_none_until_there_are_enough_bars() -> None:
    assert indicator_values(visible(cursor_at(2), 200), ["sma3"]) == {"sma3": None}


def test_unknown_indicator_is_refused() -> None:
    with pytest.raises(DomainError) as refused:
        parse_indicator("macd12")
    assert refused.value.info.code == "invalid_request"


def test_limits_are_500_steps_and_200_bars() -> None:
    assert (MAX_STEP, MAX_BARS) == (500, 200)


def test_cursor_rejects_a_reveal_count_past_the_bars() -> None:
    with pytest.raises(ValueError):
        ReplayCursor(BARS, 6)
