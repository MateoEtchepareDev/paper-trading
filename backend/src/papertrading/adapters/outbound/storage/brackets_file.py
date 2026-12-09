"""F25 leverage brackets: data_dir/futures_brackets.json when present, else the approximate
defaults. Read on every futures run, so an edited file takes effect on the next run."""

from pathlib import Path

from papertrading.domain.exchange.brackets import (
    BracketBook,
    default_bracket_book,
    parse_bracket_file,
)

BRACKET_FILE = "futures_brackets.json"


def load_brackets(data_dir: Path) -> BracketBook:
    path = data_dir / BRACKET_FILE
    if not path.is_file():
        return default_bracket_book()
    return parse_bracket_file(path.read_text(encoding="utf-8"))
