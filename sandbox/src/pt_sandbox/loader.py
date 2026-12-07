"""Load strategy source: compile, guard imports, find the Strategy class, check parameters."""

import ast
import builtins
import sys
from collections.abc import Mapping
from typing import Any

from pt_sdk import Params, Strategy
from pt_sdk.context import StrategyError

STRATEGY_FILE = "strategy.py"
BLOCKED_IMPORTS = frozenset(
    {"os", "subprocess", "socket", "ctypes", "multiprocessing", "threading"}
)
EXTRA_IMPORTS = frozenset({"numpy", "pandas", "pt_sdk"})
_real_import = builtins.__import__


def _import_allowed(top_level: str) -> bool:
    if top_level in BLOCKED_IMPORTS:
        return False
    return top_level in EXTRA_IMPORTS or top_level in sys.stdlib_module_names


def _guarded_import(
    name: str,
    globals_: Mapping[str, object] | None = None,
    locals_: Mapping[str, object] | None = None,
    fromlist: tuple[str, ...] = (),
    level: int = 0,
) -> Any:
    if level == 0 and not _import_allowed(name.partition(".")[0]):
        raise StrategyError(
            "import_not_allowed",
            f"import of {name!r} is not allowed",
            "use the standard library (not os, subprocess, socket, ctypes, multiprocessing "
            "or threading), math, numpy or pandas",
        )
    return _real_import(name, globals_, locals_, fromlist, level)


def _guarded_builtins() -> dict[str, Any]:
    safe: dict[str, Any] = dict(vars(builtins))
    safe["__import__"] = _guarded_import
    return safe


def load_strategy(code: str, params: Mapping[str, Any]) -> Strategy:
    tree = compile(code, STRATEGY_FILE, "exec")
    namespace: dict[str, Any] = {"__name__": "strategy", "__builtins__": _guarded_builtins()}
    exec(tree, namespace)
    cls = _find_class(namespace, _class_lines(code))
    strategy = cls()
    strategy.p = Params(**check_params(cls.params, params))
    return strategy


def _class_lines(code: str) -> dict[str, int]:
    tree = ast.parse(code)
    lines: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any(_names_strategy(base) for base in node.bases):
            lines.setdefault(node.name, node.lineno)
    return lines


def _names_strategy(base: ast.expr) -> bool:
    return (isinstance(base, ast.Name) and base.id == "Strategy") or (
        isinstance(base, ast.Attribute) and base.attr == "Strategy"
    )


def _find_class(namespace: Mapping[str, Any], class_lines: Mapping[str, int]) -> type[Strategy]:
    found = [
        value
        for value in namespace.values()
        if isinstance(value, type)
        and issubclass(value, Strategy)
        and value is not Strategy
        and value.__module__ == "strategy"
    ]
    if len(found) != 1:
        first = next(iter(class_lines.values()), None)
        raise StrategyError(
            "strategy_no_class",
            f"found {len(found)} Strategy subclasses, expected exactly 1",
            "define one class that subclasses Strategy: class MyStrategy(Strategy)",
            line=first,
        )
    cls = found[0]
    if cls.on_candle is Strategy.on_candle:
        raise StrategyError(
            "strategy_no_class",
            f"{cls.__name__} has no on_candle method",
            "add def on_candle(self, ctx: Context) -> None inside the class",
            line=class_lines.get(cls.__name__),
        )
    return cls


def check_params(defaults: Mapping[str, Any], given: Mapping[str, Any]) -> dict[str, Any]:
    values = dict(defaults)
    for name, value in given.items():
        if name not in defaults:
            known = ", ".join(sorted(defaults)) or "none"
            raise StrategyError(
                "strategy_params", f"unknown parameter {name!r}", f"known parameters: {known}"
            )
        values[name] = _coerce(name, defaults[name], value)
    return values


def _coerce(name: str, default: Any, value: Any) -> Any:
    if isinstance(default, float) and _is_number(value):
        return float(value)
    if _accepts(default, value):
        return value
    kind = type(default).__name__
    article = "an" if kind[:1] in "aeiou" else "a"
    raise StrategyError(
        "strategy_params",
        f"parameter {name!r} must be {article} {kind}, got {type(value).__name__}",
        f"set {name} to {article} {kind}, for example {default!r}",
    )


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _accepts(default: object, value: object) -> bool:
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(default, str):
        return isinstance(value, str)
    if isinstance(default, float):
        return _is_number(value)
    return True
