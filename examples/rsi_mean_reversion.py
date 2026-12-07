"""RSI mean reversion: buy when RSI is oversold, exit when overbought, with a stop-loss."""

import numpy as np

from pt_sdk import Context, Strategy


def rsi(close: np.ndarray, period: int) -> float:
    if close.size <= period:
        return 50.0
    deltas = np.diff(close[-(period + 1) :])
    gain = float(np.clip(deltas, 0, None).mean())
    loss = float(np.clip(-deltas, 0, None).mean())
    if loss == 0:
        return 100.0
    return 100 - 100 / (1 + gain / loss)


class RsiMeanReversion(Strategy):
    params = {"period": 14, "oversold": 30.0, "overbought": 70.0, "stop_bps": 500, "risk_pct": 95.0}  # noqa: RUF012 - plain dict defaults are the documented format
    warmup = 30

    def on_candle(self, ctx: Context) -> None:
        value = rsi(ctx.close, self.p.period)
        if ctx.position == 0:
            if value < self.p.oversold:
                ctx.buy(percent=self.p.risk_pct)
        elif value > self.p.overbought:
            ctx.cancel_all()  # frees the BTC held by the stop order for the sell below
            ctx.sell(percent=100)
        elif not ctx.open_orders:
            stop = float(ctx.close[-1]) * (1 - self.p.stop_bps / 10_000)
            ctx.sell(percent=100, stop=stop)
