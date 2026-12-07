"""Reads the strategy guide and the example strategies from disk."""

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[2]
GUIDE_PATH = PACKAGE_DIR / "guide" / "strategy_guide.md"
EXAMPLES_DIR = PACKAGE_DIR.parents[2] / "examples"


def load_guide(path: Path = GUIDE_PATH) -> str:
    return path.read_text(encoding="utf-8")


def load_examples(directory: Path = EXAMPLES_DIR) -> dict[str, str]:
    if not directory.is_dir():
        return {}
    return {file.stem: file.read_text(encoding="utf-8") for file in sorted(directory.glob("*.py"))}
