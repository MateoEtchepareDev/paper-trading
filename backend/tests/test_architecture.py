import ast
from collections.abc import Iterator
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "src" / "papertrading"

DOMAIN_FORBIDDEN = [
    "papertrading.application",
    "papertrading.adapters",
    "fastapi",
    "starlette",
    "uvicorn",
    "mcp",
    "ccxt",
    "yfinance",
    "httpx",
    "requests",
    "sqlite3",
    "pyarrow",
    "pandas",
    "numpy",
    "scipy",
    "socket",
    "docker",
]
APPLICATION_FORBIDDEN = ["papertrading.adapters", "sqlite3"]


def _module_name(package_dir: Path, file: Path) -> tuple[str, bool]:
    parts = [package_dir.name, *file.relative_to(package_dir).with_suffix("").parts]
    is_init = parts[-1] == "__init__"
    if is_init:
        parts = parts[:-1]
    return ".".join(parts), is_init


def _imports(tree: ast.AST, module: str, is_init: bool) -> Iterator[tuple[int, list[str]]]:
    package = module.split(".") if is_init else module.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, [alias.name]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                kept = len(package) - (node.level - 1)
                if kept < 0:
                    continue
                base = package[:kept] + (node.module.split(".") if node.module else [])
                target = ".".join(base)
            else:
                target = node.module or ""
            yield node.lineno, [target, *(f"{target}.{alias.name}" for alias in node.names)]


def find_violations(package_dir: Path, layer: str, forbidden: list[str]) -> list[str]:
    """Return one message per import in package_dir/layer that hits a forbidden name."""
    root = package_dir / layer
    if not root.is_dir():
        raise FileNotFoundError(root)
    violations: list[str] = []
    for file in sorted(root.rglob("*.py")):
        module, is_init = _module_name(package_dir, file)
        tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
        for lineno, candidates in _imports(tree, module, is_init):
            hit = next(
                (
                    name
                    for name in candidates
                    for bad in forbidden
                    if name == bad or name.startswith(bad + ".")
                ),
                None,
            )
            if hit is not None:
                rel = file.relative_to(package_dir).as_posix()
                violations.append(f"{rel}:{lineno}: {layer} must not import {hit}")
    return violations


def test_domain_has_no_forbidden_imports() -> None:
    assert find_violations(PACKAGE_DIR, "domain", DOMAIN_FORBIDDEN) == []


def test_application_does_not_import_adapters() -> None:
    assert find_violations(PACKAGE_DIR, "application", APPLICATION_FORBIDDEN) == []


def test_checker_reports_bad_import(tmp_path: Path) -> None:
    package = tmp_path / "fakepkg"
    domain = package / "domain"
    domain.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (domain / "__init__.py").write_text("", encoding="utf-8")
    (domain / "bad.py").write_text("import fastapi\n", encoding="utf-8")
    (domain / "good.py").write_text("import json\n", encoding="utf-8")

    violations = find_violations(package, "domain", DOMAIN_FORBIDDEN)

    assert len(violations) == 1
    assert violations[0].startswith("domain/bad.py:1:")
    assert "fastapi" in violations[0]


def test_checker_reports_relative_import(tmp_path: Path) -> None:
    package = tmp_path / "papertrading"
    application = package / "application"
    application.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (application / "__init__.py").write_text("", encoding="utf-8")
    (application / "svc.py").write_text(
        "from ..adapters.outbound import repo\n",
        encoding="utf-8",
    )

    violations = find_violations(package, "application", APPLICATION_FORBIDDEN)

    assert len(violations) == 1
    assert "papertrading.adapters" in violations[0]
