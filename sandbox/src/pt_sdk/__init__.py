"""Strategy SDK: subclass Strategy, implement on_candle(ctx), and place orders on ctx."""

from types import SimpleNamespace
from typing import Any, ClassVar

from pt_sdk.context import Context, StrategyError

__all__ = ["Context", "Params", "Strategy", "StrategyError"]


class Params(SimpleNamespace):
    """Strategy parameters as attributes: self.p.fast."""


class Strategy:
    params: ClassVar[dict[str, Any]] = {}
    warmup: ClassVar[int] = 0
    p: Params

    def on_start(self, ctx: Context) -> None:
        return None

    def on_candle(self, ctx: Context) -> None:
        raise NotImplementedError

    def on_fill(self, ctx: Context, fill: dict[str, Any]) -> None:
        return None
