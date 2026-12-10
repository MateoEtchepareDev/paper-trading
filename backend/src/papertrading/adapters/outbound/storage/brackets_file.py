"""F25 leverage brackets: data_dir/futures_brackets.json when present, else the approximate
defaults. Read on every futures run, so an edited file takes effect on the next run."""

import json
from pathlib import Path

from papertrading.domain.exchange.brackets import (
    BracketBook,
    book_to_data,
    default_bracket_book,
    parse_bracket_file,
)

BRACKET_FILE = "futures_brackets.json"


def load_brackets(data_dir: Path) -> BracketBook:
    path = data_dir / BRACKET_FILE
    if not path.is_file():
        return default_bracket_book()
    return parse_bracket_file(path.read_text(encoding="utf-8"))


def save_brackets(data_dir: Path, book: BracketBook) -> None:
    """Write the book to the data file, through a temporary file so a failed write keeps the
    old file."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / BRACKET_FILE
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(book_to_data(book), indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
