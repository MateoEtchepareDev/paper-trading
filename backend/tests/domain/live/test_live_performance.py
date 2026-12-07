"""F16 live numbers (domain, pure): return, APR after 24 h, drawdown, fees, ratios."""

from decimal import Decimal

from papertrading.domain.live.performance import METRICS_MIN_POINTS, performance
from papertrading.domain.models import Fill, Side

D = Decimal
HOUR = 3_600_000
DAY = 86_400_000


def fill(qty: str, fee: str, asset: str = "USDT") -> Fill:
    return Fill(
        trade_id=1,
        order_id=1,
        symbol="BTCUSDT",
        side=Side.BUY,
        price=D("100"),
        qty=D(qty),
        quote_qty=D("100"),
        commission=D(fee),
        commission_asset=asset,
        is_maker=False,
        time=0,
    )


def curve(values: list[str]) -> list[tuple[int, Decimal]]:
    return [(i * 60_000, D(v)) for i, v in enumerate(values)]


def test_return_realised_and_unrealised_split() -> None:
    points = curve(["100", "104"])
    perf = performance(D("100"), points, D("1"), [fill("1", "0.1")], HOUR, 525_600)
    assert perf.return_pct == D("4")
    assert perf.realized == D("1")
    assert perf.unrealized == D("3")
    assert perf.fees == {"USDT": D("0.1")}
    assert perf.fills == 1


def test_apr_only_after_a_day() -> None:
    points = curve(["100", "101"])
    short = performance(D("100"), points, D("0"), [], HOUR, 525_600)
    assert short.apr_pct is None
    long = performance(D("100"), points, D("0"), [], DAY, 525_600)
    assert long.apr_pct == D("365")


def test_drawdown_is_the_largest_fall_from_a_peak() -> None:
    perf = performance(D("100"), curve(["100", "120", "90", "95"]), D("0"), [], HOUR, 525_600)
    assert perf.max_drawdown_pct is not None
    assert round(perf.max_drawdown_pct, 2) == -25.0


def test_ratios_only_from_thirty_points() -> None:
    few = performance(D("100"), curve(["100"] * 5), D("0"), [], HOUR, 525_600)
    assert few.sharpe is None and few.sortino is None
    values = [str(100 + (i % 3)) for i in range(METRICS_MIN_POINTS)]
    many = performance(D("100"), curve(values), D("0"), [], HOUR, 525_600)
    assert many.sharpe is not None
    assert many.sortino is not None


def test_empty_curve_uses_the_start_value() -> None:
    perf = performance(D("100"), [], D("0"), [], 0, 525_600)
    assert perf.return_pct == D("0")
    assert perf.max_drawdown_pct is None
