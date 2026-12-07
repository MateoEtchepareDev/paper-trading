from pt_sdk import Context, Strategy


class BreakoutStops(Strategy):
    params = {"lookback": 20, "stop_pct": 2.0, "take_pct": 4.0, "risk_pct": 95.0}  # noqa: RUF012
    warmup = 21

    def on_fill(self, ctx: Context, fill: dict) -> None:
        if fill.get("side") == "BUY":
            ctx.state["entry"] = float(fill["price"])

    def on_candle(self, ctx: Context) -> None:
        if ctx.position == 0:
            prior_high = ctx.high[-self.p.lookback - 1 : -1].max()
            if not ctx.open_orders and ctx.close[-1] > prior_high:
                ctx.buy(percent=self.p.risk_pct)
            return
        if ctx.open_orders:
            return
        entry = ctx.state["entry"]
        ctx.sell(percent=100, stop=entry * (1 - self.p.stop_pct / 100))
        ctx.sell(percent=100, take_profit=entry * (1 + self.p.take_pct / 100))
