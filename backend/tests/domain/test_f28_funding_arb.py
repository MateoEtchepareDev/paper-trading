"""F28 B1: the funding arbitrage numbers, by hand (fees: spot taker 0.1%, futures taker 0.05%).

- 3 days at 0.01% per 8 h, nine periods: 0.09%, Positive Carry; APR 0.09% / 3 x 365 = 10.95%.
- 1,000 USDT, 10% buffer, 900 deployed: 0.018 BTC at 50,000, short 0.018 BTC futures.
  Funding per 8 h: 900 x 0.0001 = 0.09; a year: 0.09 x 3 x 365 = 98.55.
- Entry: futures 50,000 vs spot 50,000 is 0.0%, opens at -0.1%; futures 49,900 is -0.2%, waits.
- Delta neutral: spot 50,000 to 55,000 with 1 BTC: spot +5,000, futures -5,000.
- Round trip (1 BTC): fees 50 + 25 + 50 + 25 = 150; funding 5 per 8 h, breakeven 30 periods.
  After 3 periods at a flat price: funding 15, fees 150, net -135.
"""

from decimal import Decimal

from papertrading.bots.funding_arb import (
    POSITIVE_CARRY,
    REVERSE_CARRY,
    FundingArbSettings,
    Step,
    apr,
    bot_numbers,
    breakeven_periods,
    cumulative_rate,
    delta_neutral_pnl,
    direction_of,
    entry_open,
    funding_per_period,
    notional_limits,
    round_trip_fees,
    simulate_hedge,
    size_position,
    spread_of,
)

D = Decimal


def test_three_day_rate_and_direction() -> None:
    rates = [D("0.0001")] * 9
    total = cumulative_rate(rates)
    assert total == D("0.0009")
    assert direction_of(total) == POSITIVE_CARRY


def test_only_the_last_nine_periods_count() -> None:
    rates = [D("-0.01")] + [D("0.0001")] * 9
    assert cumulative_rate(rates) == D("0.0009")


def test_negative_three_day_rate_is_reverse_carry() -> None:
    assert direction_of(D("-0.0009")) == REVERSE_CARRY
    assert direction_of(D(0)) is None


def test_apr_is_three_day_rate_over_three_times_365() -> None:
    assert apr(D("0.0009")) == D("0.1095")
    assert apr(D("-0.0009")) == D("0.1095")


def test_sizing_with_ten_percent_buffer() -> None:
    sizing = size_position(POSITIVE_CARRY, D(1000), D(50000), D("0.00001"))
    assert sizing.buffer == D(100)
    assert sizing.deployed == D(900)
    assert sizing.quantity == D("0.018")
    assert sizing.notional == D(900)


def test_funding_per_period_and_year_on_the_deployed_notional() -> None:
    per_period = funding_per_period(-D(900), D("0.0001"))
    assert per_period == D("0.09")
    assert per_period * 3 * 365 == D("98.55")


def test_funding_for_a_negative_period_is_paid_by_the_short() -> None:
    assert funding_per_period(-D(900), D("-0.0001")) == D("-0.09")


def test_entry_spread_opens_at_target_and_waits_below_it() -> None:
    spread = spread_of(POSITIVE_CARRY, D(50000), D(50000))
    assert spread == D(0)
    assert entry_open(POSITIVE_CARRY, D(50000), D(50000), D("-0.001"))
    assert spread_of(POSITIVE_CARRY, D(50000), D(49900)) == D("-0.002")
    assert not entry_open(POSITIVE_CARRY, D(50000), D(49900), D("-0.001"))


def test_reverse_carry_spread_uses_the_futures_price() -> None:
    assert spread_of(REVERSE_CARRY, D(50000), D(50100)) == D("-100") / D(50100)


def test_delta_neutral_price_move() -> None:
    spot, futures = delta_neutral_pnl(D(1), D(50000), D(55000))
    assert spot == D(5000)
    assert futures == D(-5000)
    assert spot + futures == D(0)


def test_round_trip_fees_and_breakeven_for_one_bitcoin() -> None:
    settings = FundingArbSettings(spot_taker=D("0.001"), futures_taker=D("0.0005"))
    fees = round_trip_fees(D(50000), settings)
    assert fees == D(150)
    funding = funding_per_period(-D(50000), D("0.0001"))
    assert funding == D(5)
    assert breakeven_periods(fees, funding) == D(30)


def test_three_periods_at_a_flat_price_net_minus_135() -> None:
    settings = FundingArbSettings(spot_taker=D("0.001"), futures_taker=D("0.0005"))
    fees = round_trip_fees(D(50000), settings)
    funding = sum((funding_per_period(-D(50000), D("0.0001")) for _ in range(3)), D(0))
    numbers = bot_numbers(
        funding_collected=funding,
        spot_pnl=D(0),
        futures_pnl=D(0),
        fees=fees,
        rate_3d=D("0.0009"),
        runtime_ms=3 * 8 * 3_600_000,
    )
    assert funding == D(15)
    assert numbers.net == D(-135)
    assert numbers.basis_pnl == D(0)
    assert numbers.apr == D("0.1095")


def test_notional_limits_from_the_tier_cap_and_the_minimums() -> None:
    minimum, maximum = notional_limits(D(40_000_000), D(5), D(10), FundingArbSettings())
    assert maximum == D(4_000_000)
    assert minimum == D("25")


# Simulator (B1/B2), Positive Carry, fees spot 0.1% and futures 0.05%, 1,000 USDT, 10% buffer:
# open at 50,000 spot and mark: 0.018 BTC; spot cost 900, fees 0.90 + 0.45 = 1.35.
# A funding period at 0.01% on 900 notional is 0.09; the close fees are 0.90 + 0.45 = 1.35.
# Liquidation at leverage 2 and maintenance 0.5%: 50,000 x (1 + 0.995 / 2) = 74,875.

HISTORY = [D("0.0001")] * 9
LOT = D("0.00001")
SETTINGS = FundingArbSettings(leverage=2)


def _flat(funding: list[D | None]) -> list[Step]:
    return [Step(D(50000), D(50000), rate) for rate in funding]


def test_three_funding_periods_reconcile_with_both_legs() -> None:
    steps = _flat([None, D("0.0001"), D("0.0001"), D("0.0001")])
    result = simulate_hedge(steps, HISTORY, D(1000), SETTINGS, lot_step=LOT, stop_at=3)
    assert result.state == "stopped"
    assert result.periods == 3
    assert result.numbers is not None
    assert result.numbers.funding_collected == D("0.27")
    assert result.numbers.fees == D("2.70")
    assert result.numbers.basis_pnl == D(0)
    assert result.numbers.net == D("-2.43")
    assert result.equity == D("997.57")
    assert result.equity - D(1000) == result.numbers.net


def test_a_negative_period_is_paid_by_the_short() -> None:
    steps = _flat([None, D("0.0001"), D("-0.0001")])
    result = simulate_hedge(steps, HISTORY, D(1000), SETTINGS, lot_step=LOT, stop_at=2)
    assert result.numbers is not None
    assert result.numbers.funding_collected == D(0)
    assert result.equity == D("997.30")


def test_a_stop_closes_both_legs_in_one_step() -> None:
    steps = _flat([None, D("0.0001"), D("0.0001"), D("0.0001")])
    result = simulate_hedge(steps, HISTORY, D(1000), SETTINGS, lot_step=LOT, stop_at=3)
    assert result.spot_qty == D(0)
    assert result.short_qty == D(0)
    assert result.events[-1] == "3:stopped"


def test_liquidation_of_the_short_closes_the_spot_leg_and_stops() -> None:
    # 75,000 is above 74,875: the short loses (50,000 - 74,875) x 0.018 = -447.75; the spot leg
    # sells at 75,000 for 1,350 less 0.1% fee. Net: funding 0, basis 450 - 447.75 = 2.25, fees 2.70,
    # so -0.45 and equity 999.55.
    steps = [Step(D(50000), D(50000)), Step(D(60000), D(60000)), Step(D(75000), D(75000))]
    steps.append(Step(D(75000), D(75000), D("0.0001")))
    result = simulate_hedge(steps, HISTORY, D(1000), SETTINGS, lot_step=LOT)
    assert result.state == "liquidated"
    assert result.liquidation_price == D(74875)
    assert result.periods == 0
    assert result.spot_qty == D(0)
    assert result.numbers is not None
    assert result.numbers.basis_pnl == D("2.25")
    assert result.numbers.net == D("-0.45")
    assert result.equity == D("999.55")
    assert result.events[-1] == "2:liquidated"


def test_entry_waits_until_the_spread_reaches_the_target() -> None:
    steps = [Step(D(50000), D(49900)), Step(D(50000), D(50000))]
    result = simulate_hedge(steps, HISTORY, D(1000), SETTINGS, lot_step=LOT)
    assert result.state == "open"
    assert result.events == ("1:open",)
    assert result.short_qty == D("0.018")


def test_reverse_carry_is_not_run_by_the_backtest() -> None:
    result = simulate_hedge(_flat([None]), [D("-0.0001")] * 9, D(1000), SETTINGS, lot_step=LOT)
    assert result.state == "no_trade"
    assert result.numbers is None
