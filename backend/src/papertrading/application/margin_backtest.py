"""F28 phase A margin backtests: the request checks and the account terms of a run. The rules are
the same margin rules the live margin account reads."""

from papertrading.domain.errors import ErrorInfo
from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.margin import HOUR_MS, QUOTE, MarginTerms, terms_for
from papertrading.domain.exchange.margin_rules import MarginRules

MARKET = "margin"


def _bad(name: str, hint: str) -> ErrorInfo:
    return ErrorInfo(code="invalid_request", message=f"Invalid '{name}'.", hint=hint, location=name)


def check_margin_request(
    margin_mode: str,
    position_mode: str,
    trigger_price_type: str,
    bar_magnifier: bool,
    step_ms: int,
) -> ErrorInfo | None:
    """The first field error of a margin backtest, or None. The leverage is checked against the
    rules' tiers when the account is opened."""
    if margin_mode not in {m.value for m in MarginMode}:
        return _bad("margin_mode", "margin_mode must be ISOLATED or CROSS")
    if (position_mode, trigger_price_type) != ("ONE_WAY", "LAST"):
        return _bad("market", "margin takes position_mode ONE_WAY and trigger_price_type LAST")
    if bar_magnifier:
        return _bad("bar_magnifier", "the bar magnifier is not available for margin yet")
    if step_ms >= HOUR_MS:
        return _bad("timeframe", "margin backtests need candles under 1h: interest is per hour")
    return None


def check_margin_quote(quote_asset: str) -> ErrorInfo | None:
    if quote_asset != QUOTE:
        return _bad("symbol", "margin backtests need a USDT quote asset")
    return None


def margin_terms(rules: MarginRules, margin_mode: str, leverage: int, symbol: str) -> MarginTerms:
    mode = MarginMode(margin_mode)
    return terms_for(mode, rules.tier(mode, leverage), rules, symbol)
