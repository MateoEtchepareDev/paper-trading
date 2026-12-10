"""F28 phase B: aligning candles and funding for the funding arbitrage simulator (by hand)."""

from decimal import Decimal

from papertrading.bots.funding_arb import (
    FundingArbSettings,
    Step,
    build_steps,
    cumulative_rate,
    history_rates,
    simulate_hedge,
)
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.models import Candle

HOUR = 3_600_000
D = Decimal


def candle(t: int, close: float) -> Candle:
    return Candle(t=t, o=close, h=close, l=close, c=close, v=1.0)


def test_b1_steps_keep_only_bars_with_a_mark_and_bucket_the_funding() -> None:
    spot = [candle(0, 50000.0), candle(HOUR, 50100.0), candle(2 * HOUR, 50200.0)]
    marks = {0: candle(0, 50000.0), 2 * HOUR: candle(2 * HOUR, 50200.0)}
    funding = [FundingPoint(HOUR // 2, D("0.0001"))]  # half an hour in: bucket 0
    steps = build_steps(spot, marks, funding, HOUR)
    assert [(s.spot, s.mark, s.funding_rate) for s in steps] == [
        (D("50000"), D("50000"), D("0.0001")),
        (D("50200"), D("50200"), None),
    ]


def test_b1_history_is_the_rates_before_the_start_and_its_3_day_sum() -> None:
    points = [FundingPoint(k * 8 * HOUR, D(k + 1) / D(10000)) for k in range(4)]
    history = history_rates(points, 24 * HOUR)  # points at 0, 8h and 16h are before 24h
    assert history == [D("0.0001"), D("0.0002"), D("0.0003")]
    assert cumulative_rate(history) == D("0.0006")


def test_b1_three_funding_periods_at_a_flat_price_by_hand() -> None:
    # Investment 1,000, buffer 10% so 900 deployed: 0.018 BTC at 50,000.
    # Fees: spot 0.1% of 900 = 0.90, futures 0.05% of 900 = 0.45, so 1.35 at the open.
    # Funding 0.0001 on 900 per period = 0.09, three periods = 0.27.
    # Equity = 1,000 - 1.35 + 0.27 = 998.92; net = 0.27 - 1.35 = -1.08.
    steps = [Step(D(50000), D(50000))] + [Step(D(50000), D(50000), D("0.0001"))] * 3
    settings = FundingArbSettings(buffer_pct=D(10), entry_spread=D("-0.001"))
    result = simulate_hedge(
        steps,
        [D("0.0001")] * 9,
        D(1000),
        settings,
        lot_step=D("0.001"),
        step_ms=8 * HOUR,
    )
    assert result.state == "open"
    assert result.periods == 3
    assert result.numbers is not None
    assert result.numbers.funding_collected == D("0.27")
    assert result.numbers.fees == D("1.35")
    assert result.numbers.net == D("-1.08")
    assert result.numbers.apr == D("0.1095")
    assert result.equity == D("998.92")
