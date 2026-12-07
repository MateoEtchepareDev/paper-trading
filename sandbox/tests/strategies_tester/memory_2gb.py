import numpy as np

from pt_sdk import Context, Strategy


class Hog(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        block = np.ones(2 * 1024**3 // 8)  # MARK_ALLOC
        ctx.log(block.size)
