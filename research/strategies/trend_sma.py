"""H1 trend filter: hold while the close is above its N-candle simple average, else cash.

Hypothesis: crypto trends persist (time-series momentum), so stepping aside below a long average
cuts the deep bear-market drawdowns at the cost of whipsaws in ranges.
"""

from pt_sdk import Context, Strategy


class TrendSma(Strategy):
    params = {"n": 100, "band_pct": 0.0, "risk_pct": 95.0}  # noqa: RUF012
    warmup = 100

    def on_candle(self, ctx: Context) -> None:
        n = self.p.n
        avg = ctx.close[-n:].mean()
        px = ctx.close[-1]
        band = self.p.band_pct / 100.0
        if ctx.position == 0 and px > avg * (1 + band):
            ctx.buy(percent=self.p.risk_pct)
        elif ctx.position > 0 and px < avg * (1 - band):
            ctx.sell(percent=100)
