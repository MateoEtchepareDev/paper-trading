import random

import numpy as np

from pt_sdk import Context, Strategy


class RandomSeeded(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        if random.random() < 0.5:
            ctx.buy(quote=10 + 10 * np.random.random())
        elif random.random() < 0.5:
            ctx.buy(quote=20 + random.random() * 5)
