import pytest
from support import EXAMPLES_DIR, strategy_source

from pt_sandbox.loader import check_params, load_strategy
from pt_sdk.context import StrategyError


def test_examples_load_and_report_default_params() -> None:
    sma = load_strategy((EXAMPLES_DIR / "sma_cross.py").read_text(encoding="utf-8"), {})
    rsi = load_strategy((EXAMPLES_DIR / "rsi_mean_reversion.py").read_text(encoding="utf-8"), {})

    assert vars(sma.p) == {"fast": 10, "slow": 30, "risk_pct": 95.0}
    assert vars(rsi.p)["period"] == 14
    assert sma.warmup == 30


def test_run_params_override_defaults_and_int_is_accepted_for_float() -> None:
    strategy = load_strategy(strategy_source("with_params"), {"fast": 20, "ratio": 1})

    assert vars(strategy.p) == {"fast": 20, "ratio": 1.0, "label": "x"}


def test_unknown_parameter_is_strategy_params_error() -> None:
    with pytest.raises(StrategyError) as info:
        check_params({"fast": 10}, {"slow": 3})

    assert info.value.code == "strategy_params"
    assert info.value.hint is not None
    assert "fast" in info.value.hint


def test_wrong_parameter_type_is_strategy_params_error() -> None:
    with pytest.raises(StrategyError) as info:
        check_params({"fast": 10}, {"fast": "ten"})

    assert info.value.code == "strategy_params"
    assert "int" in info.value.message


@pytest.mark.parametrize("name", ["import_os", "import_third_party"])
def test_forbidden_or_unknown_imports_are_import_not_allowed(name: str) -> None:
    with pytest.raises(StrategyError) as info:
        load_strategy(strategy_source(name), {})

    assert info.value.code == "import_not_allowed"


def test_numpy_and_pandas_and_math_are_allowed() -> None:
    code = "import math\nimport numpy\nimport pandas\nfrom pt_sdk import Strategy\n"
    code += "class A(Strategy):\n    def on_candle(self, ctx):\n        return math.pi\n"

    assert load_strategy(code, {}) is not None


def test_no_strategy_class_is_strategy_no_class() -> None:
    with pytest.raises(StrategyError) as info:
        load_strategy(strategy_source("no_class"), {})

    assert info.value.code == "strategy_no_class"


def test_class_without_on_candle_is_strategy_no_class() -> None:
    with pytest.raises(StrategyError) as info:
        load_strategy(strategy_source("no_on_candle"), {})

    assert info.value.code == "strategy_no_class"
    assert "on_candle" in info.value.message


def test_syntax_error_is_raised_with_its_line() -> None:
    with pytest.raises(SyntaxError) as info:
        load_strategy("x = 1\ndef broken(:\n    pass\n", {})

    assert info.value.lineno == 2


def test_missing_on_candle_points_at_the_class_line() -> None:
    code = "from pt_sdk import Strategy\n\n\nclass Empty(Strategy):\n    warmup = 1\n"

    with pytest.raises(StrategyError) as info:
        load_strategy(code, {})

    assert info.value.code == "strategy_no_class"
    assert info.value.line == 4


def test_param_hint_uses_correct_article() -> None:
    with pytest.raises(StrategyError) as info:
        check_params({"fast": 10}, {"fast": "x"})
    assert info.value.message == "parameter 'fast' must be an int, got str"
    assert info.value.hint == "set fast to an int, for example 10"

    with pytest.raises(StrategyError) as float_info:
        check_params({"ratio": 0.5}, {"ratio": "x"})
    assert float_info.value.hint == "set ratio to a float, for example 0.5"
