"""F25 brackets: lookup by notional, table validation, the JSON loader and the approximate
defaults.

Test table TESTUSDT (hand-computed cum = previous cum + floor * (mmr - previous mmr)):
  B1  0       to 50000    125x  mmr 0.005  cum 0
  B2  50000   to 250000    50x  mmr 0.01   cum 50000 * 0.005 = 250
  B3  250000  open         20x  mmr 0.025  cum 250 + 250000 * 0.015 = 4000
"""

import json
from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.brackets import (
    Bracket,
    BracketTable,
    default_bracket_book,
    parse_bracket_file,
)

D = Decimal

B1 = Bracket(D("0"), D("50000"), 125, D("0.005"), D("0"))
B2 = Bracket(D("50000"), D("250000"), 50, D("0.01"), D("250"))
B3 = Bracket(D("250000"), None, 20, D("0.025"), D("4000"))
TEST_TABLE = BracketTable("TESTUSDT", False, (B1, B2, B3))


def test_lookup_picks_the_bracket_whose_range_holds_the_notional() -> None:
    assert TEST_TABLE.bracket_for(D("0")) == B1
    assert TEST_TABLE.bracket_for(D("49999.99")) == B1
    assert TEST_TABLE.bracket_for(D("50000")) == B2
    assert TEST_TABLE.bracket_for(D("249999")) == B2
    assert TEST_TABLE.bracket_for(D("250000")) == B3
    assert TEST_TABLE.bracket_for(D("9000000000")) == B3


def test_negative_notional_is_refused() -> None:
    with pytest.raises(DomainError) as caught:
        TEST_TABLE.bracket_for(D("-1"))
    assert caught.value.info.location == "notional"


def _rows(*rows: dict[str, object]) -> tuple[Bracket, ...]:
    return tuple(
        Bracket(
            D(str(r["floor"])),
            None if r["cap"] is None else D(str(r["cap"])),
            int(str(r["max_leverage"])),
            D(str(r["mmr"])),
            D(str(r["cum"])),
        )
        for r in rows
    )


GOOD = [
    {"floor": "0", "cap": "50000", "max_leverage": 125, "mmr": "0.005", "cum": "0"},
    {"floor": "50000", "cap": "250000", "max_leverage": 50, "mmr": "0.01", "cum": "250"},
    {"floor": "250000", "cap": None, "max_leverage": 20, "mmr": "0.025", "cum": "4000"},
]


def _edit(index: int, **changes: object) -> list[dict[str, object]]:
    rows = [dict(r) for r in GOOD]
    rows[index].update(changes)
    return rows


@pytest.mark.parametrize(
    ("rows", "location"),
    [
        ([], "brackets"),
        (_edit(0, floor="10"), "brackets[0].floor"),
        (_edit(0, cum="1"), "brackets[0].cum"),
        (_edit(1, floor="60000"), "brackets[1].floor"),  # gap after 50000
        (_edit(1, floor="40000"), "brackets[1].floor"),  # overlap
        (_edit(1, cum="200"), "brackets[1].cum"),  # cum must be 250
        (_edit(2, cum="4001"), "brackets[2].cum"),
        (_edit(1, max_leverage=130), "brackets[1].max_leverage"),  # leverage rises
        (_edit(1, mmr="0.004"), "brackets[1].mmr"),  # mmr falls
        (_edit(1, mmr="1"), "brackets[1].mmr"),
        (_edit(1, max_leverage=0), "brackets[1].max_leverage"),
        (_edit(1, cap="50000"), "brackets[1].cap"),  # cap must exceed floor
        (_edit(2, cap="300000"), "brackets[2].cap"),  # last bracket must be open
    ],
)
def test_invalid_tables_are_refused_with_the_field(
    rows: list[dict[str, object]], location: str
) -> None:
    with pytest.raises(DomainError) as caught:
        BracketTable("TESTUSDT", False, _rows(*rows))
    assert caught.value.info.code == "bracket_table_invalid"
    assert caught.value.info.location == location
    assert caught.value.info.hint


def test_a_middle_bracket_cannot_be_open() -> None:
    rows = [dict(r) for r in GOOD]
    rows[1]["cap"] = None
    with pytest.raises(DomainError) as caught:
        BracketTable("TESTUSDT", False, _rows(*rows))
    assert caught.value.info.location == "brackets[1].cap"


def _file(symbols: dict[str, object] | None = None) -> str:
    data: dict[str, object] = {
        "version": "test-1",
        "generic": {"approximate": True, "brackets": GOOD},
        "symbols": symbols or {"TESTUSDT": {"approximate": False, "brackets": GOOD}},
    }
    return json.dumps(data)


def test_loader_reads_the_spec_shape_and_keeps_the_approximate_flag() -> None:
    book = parse_bracket_file(_file())
    assert book.version == "test-1"
    table = book.table_for("TESTUSDT")
    assert table.approximate is False
    assert table.bracket_for(D("100000")).mmr == D("0.01")
    assert book.table_for("XYZUSDT") is book.generic
    assert book.generic.approximate is True


def test_loader_accepts_numbers_as_well_as_strings() -> None:
    rows = [
        {"floor": 0, "cap": 50000, "max_leverage": 125, "mmr": 0.005, "cum": 0},
        {"floor": 50000, "cap": None, "max_leverage": 50, "mmr": 0.01, "cum": 250},
    ]
    book = parse_bracket_file(_file({"TESTUSDT": {"approximate": True, "brackets": rows}}))
    assert book.table_for("TESTUSDT").bracket_for(D("60000")).cum == D("250")


@pytest.mark.parametrize(
    ("text", "location"),
    [
        ("{not json", "root"),
        ("[]", "root"),
        (json.dumps({"generic": {}, "symbols": {}}), "version"),
        (
            json.dumps(
                {"version": "x", "generic": {"approximate": "yes", "brackets": []}, "symbols": {}}
            ),
            "generic.approximate",
        ),
        (
            json.dumps(
                {
                    "version": "x",
                    "generic": {"approximate": True, "brackets": [{"floor": "0", "cap": None}]},
                    "symbols": {},
                }
            ),
            "generic.brackets[0].max_leverage",
        ),
        (
            json.dumps(
                {
                    "version": "x",
                    "generic": {
                        "approximate": True,
                        "brackets": [
                            {
                                "floor": True,
                                "cap": None,
                                "max_leverage": 1,
                                "mmr": "0.01",
                                "cum": "0",
                            }
                        ],
                    },
                    "symbols": {},
                }
            ),
            "generic.brackets[0].floor",
        ),
    ],
)
def test_malformed_files_are_refused(text: str, location: str) -> None:
    with pytest.raises(DomainError) as caught:
        parse_bracket_file(text)
    assert caught.value.info.code == "bracket_file_invalid"
    assert caught.value.info.location == location


def test_a_file_with_an_invalid_table_is_refused_by_the_table_rules() -> None:
    bad = [dict(r) for r in GOOD]
    bad[2]["cum"] = "1"
    with pytest.raises(DomainError) as caught:
        parse_bracket_file(_file({"TESTUSDT": {"approximate": True, "brackets": bad}}))
    assert caught.value.info.code == "bracket_table_invalid"
    assert caught.value.info.location == "brackets[2].cum"


def test_defaults_are_marked_approximate_and_cover_the_generic_case() -> None:
    book = default_bracket_book()
    assert book.version.startswith("approx")
    btc = book.table_for("BTCUSDT")
    eth = book.table_for("ETHUSDT")
    assert btc.approximate and eth.approximate and book.generic.approximate
    # BTCUSDT: 125x up to 50000; cum of the 5th bracket is 141300 (hand: 5e6*0.025 + 16300)
    assert btc.bracket_for(D("40000")).max_leverage == 125
    assert btc.bracket_for(D("6000000")).cum == D("141300")
    assert btc.bracket_for(D("60000000")).mmr == D("0.125")
    # ETHUSDT: 2e6 to 1e7 has mmr 0.10 and cum 116050
    assert eth.bracket_for(D("2000000")).cum == D("116050")
    assert book.table_for("SOLUSDT") is book.generic
