import numpy as np

from pt_sdk import Context, Strategy


class MemoryHog(Strategy):
    def on_candle(self, ctx: Context) -> None:
        block = np.zeros(2 * 1024**3 // 8)
        ctx.log(block.size)
