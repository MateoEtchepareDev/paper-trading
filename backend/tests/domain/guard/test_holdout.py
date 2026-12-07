"""F12 AC4 (pure part): the frozen cutoff and clipping a period to it."""

from papertrading.domain.guard.holdout import clip_period, frozen_cutoff

HOUR = 3_600_000
EARLIEST = 1_700_000_000_000 // HOUR * HOUR
LATEST = EARLIEST + 1000 * HOUR


def test_cutoff_is_latest_minus_share_of_the_span_aligned_to_a_candle() -> None:
    # 20% of 1000 hours is 200 hours back from the latest candle.
    cutoff = frozen_cutoff(EARLIEST, LATEST, 20.0, HOUR)
    assert cutoff == LATEST - 200 * HOUR
    assert cutoff % HOUR == 0


def test_cutoff_rounds_down_to_a_candle_open_time() -> None:
    shifted = frozen_cutoff(EARLIEST, LATEST - 30 * 60_000, 20.0, HOUR)
    # raw = LATEST - 30 min - 20% of (1000 h - 30 min) = LATEST - 200 h - 24 min; floor to the hour
    assert shifted == LATEST - 201 * HOUR


def test_clip_ends_the_period_at_the_cutoff() -> None:
    cutoff = LATEST - 200 * HOUR
    assert clip_period(EARLIEST, LATEST, cutoff) == (EARLIEST, cutoff)


def test_period_before_the_cutoff_is_unchanged() -> None:
    cutoff = LATEST - 200 * HOUR
    start, end = EARLIEST, cutoff - 10 * HOUR
    assert clip_period(start, end, cutoff) == (start, end)


def test_period_entirely_after_the_cutoff_is_hidden() -> None:
    cutoff = LATEST - 200 * HOUR
    assert clip_period(cutoff, LATEST, cutoff) is None
    assert clip_period(cutoff + HOUR, LATEST, cutoff) is None
