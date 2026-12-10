"""Parameters of the three preset bots, named as on Binance, with ranges, defaults and hints.

A bot's settings are checked here before anything runs. Every problem becomes a field error with
a hint, and all of them are reported together in one BotParamsError (a DomainError)."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

from papertrading.bots.funding_arb import FundingArbSettings, bounds_of, deployed_of
from papertrading.domain.errors import DomainError, ErrorInfo

GRID = "grid"
DCA = "dca"
REBALANCE = "rebalance"
FUTURES_GRID = "futures_grid"
FUNDING_ARB = "funding_arb"
BOT_TYPES = (GRID, DCA, REBALANCE, FUTURES_GRID, FUNDING_ARB)
RESERVED_NAMES = {f"bot.{kind}": kind for kind in BOT_TYPES}
FUTURES_DIRECTIONS = ("neutral", "long", "short")
FUTURES_MAX_GRIDS = 169
FUTURES_MAX_LEVERAGE = 125

THRESHOLDS = ("0.5", "1", "2", "5", "10", "20", "30", "50")
INTERVALS = ("30m", "1h", "4h", "8h", "12h", "1d", "3d", "7d", "14d", "28d")
MAX_COINS = 10
MIN_COINS = 2

Kind = Literal["decimal", "int", "choice", "bool", "text", "coins"]


@dataclass(frozen=True, slots=True)
class FieldError:
    field: str
    message: str
    hint: str


class BotParamsError(DomainError):
    """All field errors of one bot's settings, in the order of the form."""

    def __init__(self, bot: str, errors: list[FieldError]) -> None:
        first = errors[0]
        super().__init__(
            ErrorInfo(
                code="bot_params",
                message=f"{len(errors)} setting(s) of the {bot} bot need changes: "
                + "; ".join(f"{e.field}: {e.message}" for e in errors),
                hint=first.hint,
                location=first.field,
                details={e.field: f"{e.message}. {e.hint}" for e in errors},
            )
        )
        self.bot = bot
        self.errors = errors


@dataclass(frozen=True, slots=True)
class ParamSpec:
    name: str
    label: str
    kind: Kind
    required: bool = False
    default: object = None
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    choices: tuple[str, ...] = ()
    unit: str = ""
    hint: str = ""


def _d(text: str) -> Decimal:
    return Decimal(text)


GRID_PARAMS: tuple[ParamSpec, ...] = (
    ParamSpec(
        "investment",
        "Investment",
        "decimal",
        required=True,
        minimum=_d("0.00000001"),
        unit="quote",
        hint="the quote amount the grid may use, for example 1000",
    ),
    ParamSpec(
        "lower_price",
        "Lower price",
        "decimal",
        required=True,
        minimum=_d("0.00000001"),
        unit="quote",
        hint="the bottom of the grid, below the upper price",
    ),
    ParamSpec(
        "upper_price",
        "Upper price",
        "decimal",
        required=True,
        minimum=_d("0.00000001"),
        unit="quote",
        hint="the top of the grid, above the lower price",
    ),
    ParamSpec(
        "grids",
        "Number of grids",
        "int",
        default=10,
        minimum=_d("2"),
        maximum=_d("150"),
        hint="between 2 and 150",
    ),
    ParamSpec(
        "mode",
        "Grid mode",
        "choice",
        default="arithmetic",
        choices=("arithmetic", "geometric"),
        hint="arithmetic: equal price step; geometric: equal ratio between levels",
    ),
    ParamSpec(
        "trigger_price",
        "Trigger price",
        "decimal",
        minimum=_d("0.00000001"),
        unit="quote",
        hint="optional: the grid starts only when the price reaches this level",
    ),
    ParamSpec(
        "stop_loss",
        "Stop-loss price",
        "decimal",
        minimum=_d("0.00000001"),
        unit="quote",
        hint="optional: below the lower price; the bot stops when the price falls to it",
    ),
    ParamSpec(
        "take_profit",
        "Take-profit price",
        "decimal",
        minimum=_d("0.00000001"),
        unit="quote",
        hint="optional: above the upper price; the bot stops when the price rises to it",
    ),
    ParamSpec(
        "sell_base_on_stop",
        "Sell base on stop",
        "bool",
        default=False,
        hint="when the bot stops, sell the base coin it holds",
    ),
)

DCA_PARAMS: tuple[ParamSpec, ...] = (
    ParamSpec(
        "base_order",
        "Base order",
        "decimal",
        required=True,
        minimum=_d("0.00000001"),
        unit="quote",
        hint="the quote amount of the first buy of each round, fees included",
    ),
    ParamSpec(
        "dca_order",
        "DCA order",
        "decimal",
        required=True,
        minimum=_d("0.00000001"),
        unit="quote",
        hint="the quote amount of each averaging buy, fees included",
    ),
    ParamSpec(
        "price_deviation",
        "Price deviation (%)",
        "decimal",
        default=_d("1"),
        minimum=_d("0.1"),
        maximum=_d("15"),
        unit="%",
        hint="the price fall from the last buy that triggers the next DCA order: 0.1 to 15",
    ),
    ParamSpec(
        "max_dca_orders",
        "Max DCA orders per round",
        "int",
        default=5,
        minimum=_d("1"),
        maximum=_d("100"),
        hint="between 1 and 100",
    ),
    ParamSpec(
        "deviation_multiplier",
        "Price deviation multiplier",
        "decimal",
        default=_d("1"),
        minimum=_d("1"),
        maximum=_d("10"),
        hint="each next DCA step waits this many times the previous deviation: 1 to 10",
    ),
    ParamSpec(
        "dca_size_multiplier",
        "DCA order size multiplier",
        "decimal",
        default=_d("1"),
        minimum=_d("1"),
        maximum=_d("10"),
        hint="each DCA order from the second on is this many times the previous one: 1 to 10",
    ),
    ParamSpec(
        "take_profit",
        "Take profit (%)",
        "decimal",
        default=_d("1"),
        minimum=_d("0.1"),
        maximum=_d("100"),
        unit="%",
        hint="the gain over the average entry that closes the round: 0.1 to 100",
    ),
    ParamSpec(
        "take_profit_type",
        "Take profit type",
        "choice",
        default="fixed",
        choices=("fixed", "trailing"),
        hint="fixed sells at the target; trailing sells when the price falls back by the "
        "trailing %",
    ),
    ParamSpec(
        "trailing_pct",
        "Trailing (%)",
        "decimal",
        minimum=_d("0.1"),
        maximum=_d("10"),
        unit="%",
        hint="required with trailing: the fall from the peak that sells, 0.1 to 10",
    ),
    ParamSpec(
        "stop_loss",
        "Stop loss (%)",
        "decimal",
        minimum=_d("0.1"),
        maximum=_d("100"),
        unit="%",
        hint="optional: the fall below the average entry that ends the round and stops the bot",
    ),
    ParamSpec(
        "trigger_price",
        "Trigger price",
        "decimal",
        minimum=_d("0.00000001"),
        unit="quote",
        hint="optional: the first buy waits until the price reaches this level",
    ),
    ParamSpec(
        "lower_price",
        "Lower price",
        "decimal",
        minimum=_d("0.00000001"),
        unit="quote",
        hint="optional: outside the range only the base order executes",
    ),
    ParamSpec(
        "upper_price",
        "Upper price",
        "decimal",
        minimum=_d("0.00000001"),
        unit="quote",
        hint="optional: outside the range only the base order executes",
    ),
    ParamSpec(
        "cooldown_s",
        "Cooldown between rounds (s)",
        "int",
        default=60,
        minimum=_d("0"),
        maximum=_d("86400"),
        unit="s",
        hint="seconds to wait before the next round starts: 0 to 86400",
    ),
)

REBALANCE_PARAMS: tuple[ParamSpec, ...] = (
    ParamSpec(
        "quote",
        "Quote currency",
        "text",
        default="USDT",
        hint="every coin trades against this currency, for example USDT",
    ),
    ParamSpec(
        "investment",
        "Investment",
        "decimal",
        required=True,
        minimum=_d("0.00000001"),
        unit="quote",
        hint="the quote amount the portfolio starts with",
    ),
    ParamSpec(
        "coins",
        "Coins and target allocation",
        "coins",
        required=True,
        hint="2 to 10 coins, each with an allocation above 0; the allocations sum to 100",
    ),
    ParamSpec(
        "trigger_type",
        "Trigger",
        "choice",
        default="threshold",
        choices=("threshold", "time"),
        hint="threshold: rebalance when a ratio drifts; time: check at each interval",
    ),
    ParamSpec(
        "threshold",
        "Threshold (%)",
        "choice",
        default="5",
        choices=THRESHOLDS,
        unit="%",
        hint="the drift from target that triggers a rebalance: one of 0.5, 1, 2, 5, 10, 20, 30, 50",
    ),
    ParamSpec(
        "interval",
        "Time interval",
        "choice",
        default="1d",
        choices=INTERVALS,
        hint="used with the time trigger: one of 30m, 1h, 4h, 8h, 12h, 1d, 3d, 7d, 14d, 28d",
    ),
    ParamSpec(
        "stop_loss",
        "Stop loss (%)",
        "decimal",
        minimum=_d("0.1"),
        maximum=_d("100"),
        unit="%",
        hint="optional: the fall of portfolio value from the start that stops the bot",
    ),
    ParamSpec(
        "take_profit",
        "Take profit (%)",
        "decimal",
        minimum=_d("0.1"),
        maximum=_d("1000"),
        unit="%",
        hint="optional: the rise of portfolio value from the start that stops the bot",
    ),
    ParamSpec(
        "sell_all_on_stop",
        "Sell all coins on stop",
        "bool",
        default=False,
        hint="when the bot stops, sell every coin; off: the coins return to spot",
    ),
)

FUTURES_GRID_PARAMS: tuple[ParamSpec, ...] = (
    ParamSpec(
        "direction",
        "Direction",
        "choice",
        default="neutral",
        choices=FUTURES_DIRECTIONS,
        hint="neutral: starts flat; long: starts long; short: starts short",
    ),
    ParamSpec(
        "investment",
        "Investment (initial margin)",
        "decimal",
        required=True,
        minimum=_d("0.00000001"),
        unit="USDT",
        hint="the initial margin the grid reserves from the futures wallet, for example 1000",
    ),
    ParamSpec(
        "leverage",
        "Leverage",
        "int",
        default=5,
        minimum=_d("1"),
        maximum=_d(str(FUTURES_MAX_LEVERAGE)),
        unit="x",
        hint=f"1 to {FUTURES_MAX_LEVERAGE}; the symbol's bracket may cap it lower",
    ),
    ParamSpec(
        "lower_price",
        "Lower price",
        "decimal",
        required=True,
        minimum=_d("0.00000001"),
        unit="USDT",
        hint="the bottom of the grid, below the upper price",
    ),
    ParamSpec(
        "upper_price",
        "Upper price",
        "decimal",
        required=True,
        minimum=_d("0.00000001"),
        unit="USDT",
        hint="the top of the grid, above the lower price",
    ),
    ParamSpec(
        "grids",
        "Number of grids",
        "int",
        default=10,
        minimum=_d("2"),
        maximum=_d(str(FUTURES_MAX_GRIDS)),
        hint=f"between 2 and {FUTURES_MAX_GRIDS}",
    ),
    ParamSpec(
        "mode",
        "Grid spacing",
        "choice",
        default="arithmetic",
        choices=("arithmetic", "geometric"),
        hint="arithmetic: equal price step; geometric: equal ratio between levels",
    ),
    ParamSpec(
        "trigger_price",
        "Trigger price",
        "decimal",
        minimum=_d("0.00000001"),
        unit="USDT",
        hint="optional: the grid starts only when the price reaches this level",
    ),
    ParamSpec(
        "upper_stop_price",
        "Upper stop price",
        "decimal",
        minimum=_d("0.00000001"),
        unit="USDT",
        hint="optional, above the upper price. Neutral: stop top; long: take profit; "
        "short: stop loss. The bot stops when the price reaches it",
    ),
    ParamSpec(
        "lower_stop_price",
        "Lower stop price",
        "decimal",
        minimum=_d("0.00000001"),
        unit="USDT",
        hint="optional, below the lower price. Neutral: stop bottom; long: stop loss; "
        "short: take profit. The bot stops when the price reaches it",
    ),
    ParamSpec(
        "on_stop",
        "On stop",
        "choice",
        default="keep",
        choices=("keep", "close"),
        hint="close: the bot closes its position when it stops; keep: the position stays open",
    ),
)

FUNDING_ARB_PARAMS: tuple[ParamSpec, ...] = (
    ParamSpec(
        "symbol",
        "Pair",
        "text",
        required=True,
        hint="the spot pair and its USDT-M perpetual, for example BTCUSDT",
    ),
    ParamSpec(
        "investment",
        "Investment",
        "decimal",
        required=True,
        minimum=_d("0.00000001"),
        unit="USDT",
        hint="the USDT the bot starts with; the buffer is held back from it",
    ),
    ParamSpec(
        "buffer_pct",
        "Buffer",
        "decimal",
        default=_d("10"),
        minimum=_d("0"),
        maximum=_d("90"),
        unit="%",
        hint="the share of the investment held back and not deployed",
    ),
    ParamSpec(
        "leverage",
        "Leverage",
        "int",
        default=2,
        minimum=_d("1"),
        maximum=_d("20"),
        hint="the futures leverage; it sets the liquidation price, not the hedge size",
    ),
    ParamSpec(
        "entry_spread",
        "Entry spread",
        "decimal",
        default=_d("-0.1"),
        minimum=_d("-5"),
        maximum=_d("5"),
        unit="%",
        hint="open when the spread reaches this value, for example -0.1",
    ),
    ParamSpec(
        "exit_spread",
        "Exit spread",
        "decimal",
        default=_d("-0.1"),
        minimum=_d("-5"),
        maximum=_d("5"),
        unit="%",
        hint="close when the spread reaches this value, for example -0.1",
    ),
)

SPECS: dict[str, tuple[ParamSpec, ...]] = {
    GRID: GRID_PARAMS,
    DCA: DCA_PARAMS,
    REBALANCE: REBALANCE_PARAMS,
    FUTURES_GRID: FUTURES_GRID_PARAMS,
    FUNDING_ARB: FUNDING_ARB_PARAMS,
}


def specs_for(bot: str) -> tuple[ParamSpec, ...]:
    if bot not in SPECS:
        raise DomainError(
            ErrorInfo(
                code="unknown_bot",
                message=f"No bot named {bot!r}.",
                hint=f"use one of {', '.join(BOT_TYPES)}",
                location="bot",
            )
        )
    return SPECS[bot]


def _as_decimal(raw: object) -> Decimal | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else None
    if isinstance(raw, int | float | str):
        try:
            value = Decimal(str(raw).strip())
        except InvalidOperation:
            return None
        return value if value.is_finite() else None
    return None


def _check_scalar(spec: ParamSpec, raw: object) -> tuple[object | None, FieldError | None]:
    if spec.kind == "decimal":
        value = _as_decimal(raw)
        if value is None:
            return None, FieldError(spec.name, "must be a number", spec.hint)
        if spec.minimum is not None and value < spec.minimum:
            return None, FieldError(spec.name, f"{value} is below {spec.minimum}", spec.hint)
        if spec.maximum is not None and value > spec.maximum:
            return None, FieldError(spec.name, f"{value} is above {spec.maximum}", spec.hint)
        return value, None
    if spec.kind == "int":
        value = _as_decimal(raw)
        if value is None or value != value.to_integral_value():
            return None, FieldError(spec.name, "must be a whole number", spec.hint)
        if spec.minimum is not None and value < spec.minimum:
            return None, FieldError(spec.name, f"{value} is below {spec.minimum}", spec.hint)
        if spec.maximum is not None and value > spec.maximum:
            return None, FieldError(spec.name, f"{value} is above {spec.maximum}", spec.hint)
        return int(value), None
    if spec.kind == "choice":
        text = _choice_text(raw, spec.choices)
        if text not in spec.choices:
            return None, FieldError(
                spec.name, f"{text!r} is not one of {', '.join(spec.choices)}", spec.hint
            )
        return text, None
    if spec.kind == "bool":
        if not isinstance(raw, bool):
            return None, FieldError(spec.name, "must be true or false", spec.hint)
        return raw, None
    if spec.kind == "text":
        text = str(raw).strip().upper()
        if not text.isalnum():
            return None, FieldError(spec.name, "must be a currency code", spec.hint)
        return text, None
    return _coins(spec, raw)


def _coins(spec: ParamSpec, raw: object) -> tuple[object | None, FieldError | None]:
    if not isinstance(raw, list | tuple):
        return None, FieldError(spec.name, "must be a list of {coin, allocation}", spec.hint)
    if not MIN_COINS <= len(raw) <= MAX_COINS:
        return None, FieldError(
            spec.name, f"{len(raw)} coins; need {MIN_COINS} to {MAX_COINS}", spec.hint
        )
    coins: list[tuple[str, Decimal]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            return None, FieldError(spec.name, "each coin must be {coin, allocation}", spec.hint)
        coin = str(item.get("coin", "")).strip().upper()
        allocation = _as_decimal(item.get("allocation"))
        if not coin.isalnum():
            return None, FieldError(spec.name, f"bad coin code {coin!r}", spec.hint)
        if allocation is None or allocation <= 0:
            return None, FieldError(spec.name, f"{coin} needs an allocation above 0", spec.hint)
        coins.append((coin, allocation))
    if len({coin for coin, _ in coins}) != len(coins):
        return None, FieldError(spec.name, "a coin is listed twice", spec.hint)
    total = sum((allocation for _, allocation in coins), Decimal(0))
    if total != 100:
        return None, FieldError(spec.name, f"allocations sum to {total}, not 100", spec.hint)
    return coins, None


def _cross_grid(values: dict[str, object]) -> list[FieldError]:
    errors: list[FieldError] = []
    lower = _dec(values, "lower_price")
    upper = _dec(values, "upper_price")
    if lower is not None and upper is not None and lower >= upper:
        errors.append(FieldError("upper_price", "must be above the lower price", "swap the two"))
    trigger = _dec(values, "trigger_price")
    if (
        trigger is not None
        and lower is not None
        and upper is not None
        and not (lower <= trigger <= upper)
    ):
        errors.append(FieldError("trigger_price", "must be between the lower and upper price", ""))
    stop = _dec(values, "stop_loss")
    if stop is not None and lower is not None and stop >= lower:
        errors.append(FieldError("stop_loss", "must be below the lower price", "lower it"))
    take = _dec(values, "take_profit")
    if take is not None and upper is not None and take <= upper:
        errors.append(FieldError("take_profit", "must be above the upper price", "raise it"))
    return errors


def _cross_dca(values: dict[str, object]) -> list[FieldError]:
    errors: list[FieldError] = []
    lower = _dec(values, "lower_price")
    upper = _dec(values, "upper_price")
    if lower is not None and upper is not None and lower >= upper:
        errors.append(FieldError("upper_price", "must be above the lower price", "swap the two"))
    if values.get("take_profit_type") == "trailing" and values.get("trailing_pct") is None:
        errors.append(
            FieldError("trailing_pct", "needed with a trailing take profit", "set it, e.g. 1")
        )
    return errors


def _cross_rebalance(values: dict[str, object]) -> list[FieldError]:
    errors: list[FieldError] = []
    take = _dec(values, "take_profit")
    stop = _dec(values, "stop_loss")
    if take is not None and take <= 0:
        errors.append(FieldError("take_profit", "must be above 0", "set a positive value"))
    if stop is not None and stop <= 0:
        errors.append(FieldError("stop_loss", "must be above 0", "set a positive value"))
    return errors


def _cross_futures_grid(values: dict[str, object]) -> list[FieldError]:
    errors: list[FieldError] = []
    lower = _dec(values, "lower_price")
    upper = _dec(values, "upper_price")
    if lower is not None and upper is not None and lower >= upper:
        errors.append(FieldError("upper_price", "must be above the lower price", "swap the two"))
    trigger = _dec(values, "trigger_price")
    if (
        trigger is not None
        and lower is not None
        and upper is not None
        and not (lower <= trigger <= upper)
    ):
        errors.append(FieldError("trigger_price", "must be between the lower and upper price", ""))
    top = _dec(values, "upper_stop_price")
    if top is not None and upper is not None and top <= upper:
        errors.append(FieldError("upper_stop_price", "must be above the upper price", "raise it"))
    bottom = _dec(values, "lower_stop_price")
    if bottom is not None and lower is not None and bottom >= lower:
        errors.append(FieldError("lower_stop_price", "must be below the lower price", "lower it"))
    return errors


def _cross_funding_arb(values: dict[str, object]) -> list[FieldError]:
    symbol = values.get("symbol")
    if isinstance(symbol, str) and not symbol.endswith("USDT"):
        return [
            FieldError("symbol", "must be quoted in USDT", "the USDT-M perpetual settles in USDT")
        ]
    investment = _dec(values, "investment")
    buffer_pct = _dec(values, "buffer_pct")
    if investment is not None and buffer_pct is not None:
        _, maximum = bounds_of(FundingArbSettings())
        if deployed_of(investment, buffer_pct) > maximum:
            return [
                FieldError(
                    "investment",
                    f"deploys above the notional maximum of {maximum} USDT",
                    "lower the investment or raise the buffer",
                )
            ]
    return []


_CROSS = {
    GRID: _cross_grid,
    DCA: _cross_dca,
    REBALANCE: _cross_rebalance,
    FUTURES_GRID: _cross_futures_grid,
    FUNDING_ARB: _cross_funding_arb,
}


def _dec(values: Mapping[str, object], name: str) -> Decimal | None:
    value = values.get(name)
    return value if isinstance(value, Decimal) else None


def validate_bot_params(bot: str, raw: Mapping[str, object]) -> dict[str, object]:
    """Check and normalise one bot's settings. Returns typed values with defaults filled in.

    Unknown names, missing required settings, out-of-range values and cross-field conflicts all
    become field errors; they are raised together as BotParamsError."""
    specs = specs_for(bot)
    known = {spec.name for spec in specs}
    errors = [
        FieldError(name, "is not a setting of this bot", f"use: {', '.join(sorted(known))}")
        for name in raw
        if name not in known
    ]
    values: dict[str, object] = {}
    for spec in specs:
        given = raw.get(spec.name)
        if given is None:
            if spec.required:
                errors.append(FieldError(spec.name, "is required", spec.hint))
            elif spec.default is not None:
                values[spec.name] = spec.default
            continue
        value, error = _check_scalar(spec, given)
        if error is not None:
            errors.append(error)
        elif value is not None:
            values[spec.name] = value
    if not errors:
        errors = _CROSS[bot](values)
    if errors:
        raise BotParamsError(bot, errors)
    return values


def strategy_params(bot: str, values: Mapping[str, object]) -> dict[str, object]:
    """The values as the sandbox takes them: decimals become floats, missing optionals stay None."""
    out: dict[str, object] = {}
    for spec in specs_for(bot):
        value = values.get(spec.name)
        if spec.kind == "decimal" and isinstance(value, Decimal):
            out[spec.name] = float(value)
        elif spec.kind == "coins":
            continue
        else:
            out[spec.name] = value
    return out


def _choice_text(raw: object, choices: tuple[str, ...]) -> str:
    """A number sent for a numeric choice matches it by value: 10.0, 10 and "10" all mean the
    choice "10" (JSON clients often send numbers as floats)."""
    text = str(raw).strip()
    if text in choices or isinstance(raw, bool):
        return text
    try:
        value = Decimal(text)
    except ArithmeticError:
        return text
    for choice in choices:
        try:
            if Decimal(choice) == value:
                return choice
        except ArithmeticError:
            continue
    return text
