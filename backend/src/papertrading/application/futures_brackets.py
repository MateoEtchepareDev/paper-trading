"""F25 leverage brackets for the person: the tiers of each symbol, and a saved edit of one symbol's
tiers. A table is checked by the same rules as the data file, with each error at tiers[i].field.
A tier without cum gets the derived one: cum_i = cum_(i-1) + floor_i x (mmr_i - mmr_(i-1)), and 0
for the first tier. A tier with cum must match that value."""

from collections.abc import Callable, Mapping
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from typing import Any

from papertrading.domain.errors import DomainError, fmt_decimal
from papertrading.domain.exchange.brackets import Bracket, BracketBook, BracketTable
from papertrading.domain.exchange.futures_errors import FuturesErrorCode, futures_error

_ZERO = Decimal(0)
_NUMBER_HINT = 'expected a number as a string, such as "0.01"'

Tier = tuple[Decimal, Decimal | None, int, Decimal, Decimal | None]


def _tier_error(location: str, hint: str) -> DomainError:
    return futures_error(
        FuturesErrorCode.BRACKET_TABLE, "Leverage bracket table is invalid.", hint, location
    )


def _number(raw: object, location: str) -> Decimal:
    if raw is None or isinstance(raw, bool):
        raise _tier_error(location, _NUMBER_HINT)
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        raise _tier_error(location, _NUMBER_HINT) from None
    if not value.is_finite():
        raise _tier_error(location, _NUMBER_HINT)
    return value


def _optional_number(raw: object, location: str) -> Decimal | None:
    return None if raw is None else _number(raw, location)


def _integer(raw: object, location: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _tier_error(location, "expected a whole number, such as 20")
    return raw


def _tier(index: int, raw: object) -> Tier:
    where = f"tiers[{index}]"
    if not isinstance(raw, Mapping):
        raise _tier_error(where, "expected an object with floor, cap, max_leverage, mmr and cum")
    return (
        _number(raw.get("floor"), f"{where}.floor"),
        _optional_number(raw.get("cap"), f"{where}.cap"),
        _integer(raw.get("max_leverage"), f"{where}.max_leverage"),
        _number(raw.get("mmr"), f"{where}.mmr"),
        _optional_number(raw.get("cum"), f"{where}.cum"),
    )


def _tier_location(location: str | None) -> str:
    """The table's own checks name brackets[i].field; the API names the tiers."""
    if location is None or location == "brackets":
        return "tiers"
    return location.replace("brackets[", "tiers[", 1)


def build_table(symbol: str, tiers: object) -> BracketTable:
    """A checked table from the API's tiers. Raises the table's error with tiers[i].field."""
    if not isinstance(tiers, list):
        raise _tier_error("tiers", "expected a list of tiers, lowest notional first")
    brackets: list[Bracket] = []
    for index, raw in enumerate(tiers):
        floor, cap, max_leverage, mmr, cum = _tier(index, raw)
        if cum is None:
            prev = brackets[-1] if brackets else None
            cum = _ZERO if prev is None else prev.cum + floor * (mmr - prev.mmr)
        brackets.append(Bracket(floor, cap, max_leverage, mmr, cum))
    try:
        return BracketTable(symbol=symbol, approximate=False, brackets=tuple(brackets))
    except DomainError as exc:
        info = replace(exc.info, location=_tier_location(exc.info.location))
        raise DomainError(info) from None


def table_out(symbol: str, table: BracketTable, source: str) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "source": source,
        "approximate": table.approximate,
        "tiers": [
            {
                "floor": fmt_decimal(b.floor),
                "cap": None if b.cap is None else fmt_decimal(b.cap),
                "max_leverage": b.max_leverage,
                "mmr": fmt_decimal(b.mmr),
                "cum": fmt_decimal(b.cum),
            }
            for b in table.brackets
        ],
    }


class BracketService:
    def __init__(
        self, load: Callable[[], BracketBook], save: Callable[[BracketBook], None]
    ) -> None:
        self._load = load
        self._save = save

    def view(self) -> dict[str, Any]:
        """Every explicit table and the generic one; `approximate` marks the defaults."""
        book = self._load()
        return {
            "version": book.version,
            "generic": table_out("*", book.generic, "generic"),
            "symbols": [
                table_out(symbol, table, "symbol") for symbol, table in sorted(book.tables.items())
            ],
        }

    def table(self, symbol: str) -> dict[str, Any]:
        """The table a symbol trades under: its own, else the generic (approximate) one."""
        book = self._load()
        source = "symbol" if symbol in book.tables else "generic"
        return table_out(symbol, book.table_for(symbol), source)

    def save(self, symbol: str, tiers: object) -> dict[str, Any]:
        """Check the tiers and save them as the symbol's table in the data file. The running
        futures service keeps the table it started with; a restart picks the file up."""
        table = build_table(symbol, tiers)
        book = self._load()
        tables = dict(book.tables)
        tables[symbol] = table
        self._save(BracketBook(book.version, book.generic, tables))
        return table_out(symbol, table, "symbol")
