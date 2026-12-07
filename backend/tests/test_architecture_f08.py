import ast
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "src" / "papertrading"
HEAVY_PACKAGES = ("ccxt", "pandas", "pyarrow")


def _top_level_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def _heavy_imports(layer: str) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for file in sorted((PACKAGE_DIR / layer).rglob("*.py")):
        hits = _top_level_imports(file) & set(HEAVY_PACKAGES)
        if hits:
            found[file.relative_to(PACKAGE_DIR).as_posix()] = hits
    return found


def test_application_does_not_import_ccxt_pandas_or_pyarrow() -> None:
    assert _heavy_imports("application") == {}


def test_domain_does_not_import_ccxt_pandas_or_pyarrow() -> None:
    assert _heavy_imports("domain") == {}
