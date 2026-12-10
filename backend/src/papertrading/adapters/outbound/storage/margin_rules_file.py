"""F28 margin rules: data_dir/margin_rules.json when present, else the approximate defaults.
Read when a margin account is opened; an account keeps the values it was opened with."""

import json
from pathlib import Path

from papertrading.domain.exchange.margin_rules import (
    MarginRules,
    default_margin_rules,
    margin_rules_to_data,
    parse_margin_rules,
)

RULES_FILE = "margin_rules.json"


def load_margin_rules_file(data_dir: Path) -> MarginRules:
    path = data_dir / RULES_FILE
    if not path.is_file():
        return default_margin_rules()
    return parse_margin_rules(path.read_text(encoding="utf-8"))


def save_margin_rules_file(data_dir: Path, rules: MarginRules) -> None:
    """Write through a temporary file, so a failed write keeps the old file."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / RULES_FILE
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(margin_rules_to_data(rules), indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
