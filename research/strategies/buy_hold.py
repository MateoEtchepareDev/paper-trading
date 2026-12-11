"""H0 baseline: buy once, hold to the end."""

from pt_sdk import Context, Strategy


class BuyHold(Strategy):
    params = {"risk_pct": 95.0}  # noqa: RUF012

    def on_candle(self, ctx: Context) -> None:
        if ctx.position == 0 and not ctx.state.get("bought"):
            ctx.buy(percent=self.p.risk_pct)
            ctx.state["bought"] = True
