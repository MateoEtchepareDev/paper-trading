"""H3 short-term mean reversion in an uptrend: buy when RSI(k) is deeply oversold while the close
is above a long average; sell when the close goes back above a short average or after max_bars.

Hypothesis: sharp dips inside an uptrend overshoot and snap back (Connors RSI-2 style).
"""

import numpy as np

from pt_sdk import Context, Strategy


def rsi(close: np.ndarray, k: int) -> float:
    d = np.diff(close[-(k * 10 + 1) :])
    up = np.where(d > 0, d, 0.0)
    dn = np.where(d < 0, -d, 0.0)
    a = 1.0 / k
    au, ad = up[:k].mean(), dn[:k].mean()
    for u, v in zip(up[k:], dn[k:], strict=True):
        au = au + a * (u - au)
        ad = ad + a * (v - ad)
    if ad == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + au / ad)


class Rsi2Trend(Strategy):
    params = {"k": 2, "entry": 10.0, "trend": 200, "exit_ma": 5, "max_bars": 20, "risk_pct": 95.0}  # noqa: RUF012
    warmup = 210

    def on_candle(self, ctx: Context) -> None:
        px = ctx.close[-1]
        if ctx.position == 0:
            up = px > ctx.close[-self.p.trend :].mean()
            if up and rsi(ctx.close, self.p.k) < self.p.entry:
                ctx.buy(percent=self.p.risk_pct)
                ctx.state["held"] = 0
        else:
            ctx.state["held"] = ctx.state.get("held", 0) + 1
            if px > ctx.close[-self.p.exit_ma :].mean() or ctx.state["held"] >= self.p.max_bars:
                ctx.sell(percent=100)
