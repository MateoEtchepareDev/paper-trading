"""F25 leverage and maintenance brackets per USDⓈ-M symbol.

The brackets are a data file (Binance's bracket endpoint needs an API key). The defaults below
are approximate and marked as such; check Binance's Leverage & Margin page.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from papertrading.domain.errors import DomainError, fmt_decimal
from papertrading.domain.exchange.futures_errors import FuturesErrorCode, futures_error

_ZERO = Decimal("0")
_ONE = Decimal("1")
GENERIC_SYMBOL = "*"


@dataclass(frozen=True, slots=True)
class Bracket:
    floor: Decimal
    cap: Decimal | None
    max_leverage: int
    mmr: Decimal
    cum: Decimal

    def contains(self, notional: Decimal) -> bool:
        return notional >= self.floor and (self.cap is None or notional < self.cap)


def _bracket_error(symbol: str, location: str, hint: str) -> DomainError:
    return futures_error(
        FuturesErrorCode.BRACKET_TABLE,
        f"Leverage bracket table for {symbol} is invalid.",
        hint,
        location,
    )


def _check_bracket(symbol: str, index: int, b: Bracket, prev: Bracket | None) -> None:
    where = f"brackets[{index}]"
    if b.max_leverage < 1:
        raise _bracket_error(symbol, f"{where}.max_leverage", "max leverage must be at least 1")
    if not _ZERO < b.mmr < _ONE:
        raise _bracket_error(
            symbol, f"{where}.mmr", "maintenance margin rate must be between 0 and 1"
        )
    if b.cap is not None and b.cap <= b.floor:
        raise _bracket_error(symbol, f"{where}.cap", "cap must be above floor")
    if prev is None:
        if b.floor != _ZERO:
            raise _bracket_error(symbol, f"{where}.floor", "the first bracket must start at 0")
        if b.cum != _ZERO:
            raise _bracket_error(symbol, f"{where}.cum", "the first bracket must have cum 0")
        return
    if prev.cap is None:
        raise _bracket_error(symbol, f"brackets[{index - 1}].cap", "only the last bracket is open")
    if prev.cap != b.floor:
        hint = f"floor must equal the previous cap {fmt_decimal(prev.cap)}; brackets are contiguous"
        raise _bracket_error(symbol, f"{where}.floor", hint)
    if b.max_leverage > prev.max_leverage:
        raise _bracket_error(symbol, f"{where}.max_leverage", "max leverage must not rise")
    if b.mmr <= prev.mmr:
        raise _bracket_error(symbol, f"{where}.mmr", "maintenance margin rate must rise")
    expected = prev.cum + b.floor * (b.mmr - prev.mmr)
    if b.cum != expected:
        hint = f"cum must be previous cum + floor * (mmr - previous mmr) = {fmt_decimal(expected)}"
        raise _bracket_error(symbol, f"{where}.cum", hint)


def _check_brackets(symbol: str, brackets: Sequence[Bracket]) -> None:
    if not brackets:
        raise _bracket_error(symbol, "brackets", "a table needs at least one bracket")
    prev: Bracket | None = None
    for index, b in enumerate(brackets):
        _check_bracket(symbol, index, b, prev)
        prev = b
    if prev is not None and prev.cap is not None:
        raise _bracket_error(
            symbol, f"brackets[{len(brackets) - 1}].cap", "the last bracket must be open (cap null)"
        )


@dataclass(frozen=True, slots=True)
class BracketTable:
    symbol: str
    approximate: bool
    brackets: tuple[Bracket, ...]

    def __post_init__(self) -> None:
        _check_brackets(self.symbol, self.brackets)

    def bracket_for(self, notional: Decimal) -> Bracket:
        if notional < _ZERO:
            raise futures_error(
                FuturesErrorCode.POSITION_INVALID,
                "Notional must not be negative.",
                "pass the absolute notional of the position",
                "notional",
            )
        for b in self.brackets:
            if b.contains(notional):
                return b
        return self.brackets[-1]


@dataclass(frozen=True, slots=True)
class BracketBook:
    version: str
    generic: BracketTable
    tables: Mapping[str, BracketTable]

    def table_for(self, symbol: str) -> BracketTable:
        return self.tables.get(symbol, self.generic)


def _file_error(hint: str, location: str) -> DomainError:
    return futures_error(
        FuturesErrorCode.BRACKET_FILE, "Leverage bracket file is invalid.", hint, location
    )


def _mapping(raw: object, location: str) -> Mapping[str, object]:
    if not isinstance(raw, Mapping):
        raise _file_error("expected a JSON object", location)
    return {str(k): v for k, v in raw.items()}  # type: ignore[misc]


def _list(raw: object, location: str) -> list[object]:
    if not isinstance(raw, list):
        raise _file_error("expected a JSON array", location)
    return list(raw)  # type: ignore[arg-type]


def _decimal(raw: object, location: str) -> Decimal:
    if isinstance(raw, bool) or not isinstance(raw, str | int | float):
        raise _file_error("expected a number or a numeric string", location)
    try:
        return Decimal(str(raw))
    except InvalidOperation:
        raise _file_error(f"{raw!r} is not a number", location) from None


def _int(raw: object, location: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _file_error("expected an integer", location)
    return raw


def _bracket(raw: object, location: str) -> Bracket:
    obj = _mapping(raw, location)
    cap_raw = obj.get("cap")
    cap = None if cap_raw is None else _decimal(cap_raw, f"{location}.cap")
    return Bracket(
        floor=_decimal(obj.get("floor"), f"{location}.floor"),
        cap=cap,
        max_leverage=_int(obj.get("max_leverage"), f"{location}.max_leverage"),
        mmr=_decimal(obj.get("mmr"), f"{location}.mmr"),
        cum=_decimal(obj.get("cum"), f"{location}.cum"),
    )


def _table(symbol: str, raw: object, location: str) -> BracketTable:
    obj = _mapping(raw, location)
    approximate = obj.get("approximate")
    if not isinstance(approximate, bool):
        raise _file_error("expected true or false", f"{location}.approximate")
    rows = _list(obj.get("brackets"), f"{location}.brackets")
    brackets = tuple(_bracket(row, f"{location}.brackets[{i}]") for i, row in enumerate(rows))
    return BracketTable(symbol=symbol, approximate=approximate, brackets=brackets)


def load_bracket_book(data: object) -> BracketBook:
    """Build a book from the parsed JSON shape: version, generic, symbols."""
    root = _mapping(data, "root")
    version = root.get("version")
    if not isinstance(version, str):
        raise _file_error("expected a version string", "version")
    generic = _table(GENERIC_SYMBOL, root.get("generic"), "generic")
    symbols = _mapping(root.get("symbols"), "symbols")
    tables = {sym: _table(sym, raw, f"symbols.{sym}") for sym, raw in symbols.items()}
    return BracketBook(version=version, generic=generic, tables=tables)


def parse_bracket_file(text: str) -> BracketBook:
    try:
        data: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _file_error(f"not valid JSON: {exc.msg}", "root") from None
    return load_bracket_book(data)


DEFAULT_BRACKET_DATA: dict[str, object] = {
    "version": "approx-2026-12",
    "generic": {
        "approximate": True,
        "brackets": [
            {"floor": "0", "cap": "50000", "max_leverage": 20, "mmr": "0.01", "cum": "0"},
            {"floor": "50000", "cap": "250000", "max_leverage": 10, "mmr": "0.025", "cum": "750"},
            {"floor": "250000", "cap": "1000000", "max_leverage": 5, "mmr": "0.05", "cum": "7000"},
            {"floor": "1000000", "cap": None, "max_leverage": 2, "mmr": "0.10", "cum": "57000"},
        ],
    },
    "symbols": {
        "BTCUSDT": {
            "approximate": True,
            "brackets": [
                {"floor": "0", "cap": "50000", "max_leverage": 125, "mmr": "0.004", "cum": "0"},
                {
                    "floor": "50000",
                    "cap": "250000",
                    "max_leverage": 100,
                    "mmr": "0.005",
                    "cum": "50",
                },
                {
                    "floor": "250000",
                    "cap": "1000000",
                    "max_leverage": 50,
                    "mmr": "0.01",
                    "cum": "1300",
                },
                {
                    "floor": "1000000",
                    "cap": "5000000",
                    "max_leverage": 20,
                    "mmr": "0.025",
                    "cum": "16300",
                },
                {
                    "floor": "5000000",
                    "cap": "20000000",
                    "max_leverage": 10,
                    "mmr": "0.05",
                    "cum": "141300",
                },
                {
                    "floor": "20000000",
                    "cap": "50000000",
                    "max_leverage": 5,
                    "mmr": "0.10",
                    "cum": "1141300",
                },
                {
                    "floor": "50000000",
                    "cap": None,
                    "max_leverage": 4,
                    "mmr": "0.125",
                    "cum": "2391300",
                },
            ],
        },
        "ETHUSDT": {
            "approximate": True,
            "brackets": [
                {"floor": "0", "cap": "10000", "max_leverage": 75, "mmr": "0.005", "cum": "0"},
                {"floor": "10000", "cap": "100000", "max_leverage": 50, "mmr": "0.01", "cum": "50"},
                {
                    "floor": "100000",
                    "cap": "500000",
                    "max_leverage": 25,
                    "mmr": "0.02",
                    "cum": "1050",
                },
                {
                    "floor": "500000",
                    "cap": "2000000",
                    "max_leverage": 10,
                    "mmr": "0.05",
                    "cum": "16050",
                },
                {
                    "floor": "2000000",
                    "cap": "10000000",
                    "max_leverage": 5,
                    "mmr": "0.10",
                    "cum": "116050",
                },
                {
                    "floor": "10000000",
                    "cap": None,
                    "max_leverage": 3,
                    "mmr": "0.15",
                    "cum": "616050",
                },
            ],
        },
    },
}


def default_bracket_book() -> BracketBook:
    return load_bracket_book(DEFAULT_BRACKET_DATA)


def _table_rows(table: BracketTable) -> list[list[str]]:
    return [
        [
            fmt_decimal(b.floor),
            "" if b.cap is None else fmt_decimal(b.cap),
            str(b.max_leverage),
            fmt_decimal(b.mmr),
            fmt_decimal(b.cum),
        ]
        for b in table.brackets
    ]


def bracket_digest(book: BracketBook) -> str:
    """A hash of the table values (not the label): the run fingerprint records it, so an edited
    table is visibly a different run."""
    rows: dict[str, list[list[str]]] = {GENERIC_SYMBOL: _table_rows(book.generic)}
    for symbol in sorted(book.tables):
        rows[symbol] = _table_rows(book.tables[symbol])
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode("utf-8")).hexdigest()


def _table_data(table: BracketTable) -> dict[str, object]:
    return {
        "approximate": table.approximate,
        "brackets": [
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


def book_to_data(book: BracketBook) -> dict[str, object]:
    """The JSON shape of the brackets file (the inverse of load_bracket_book)."""
    return {
        "version": book.version,
        "generic": _table_data(book.generic),
        "symbols": {sym: _table_data(t) for sym, t in sorted(book.tables.items())},
    }
