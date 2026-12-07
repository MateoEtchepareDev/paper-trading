import random

import numpy as np

from pt_sdk import Context, Strategy


class GoodRandom(Strategy):
    params = {"chance": 0.5}  # noqa: RUF012 - plain dict defaults are the documented format
    warmup = 1

    def on_candle(self, ctx: Context) -> None:
        if random.random() < self.p.chance:
            ctx.buy(quantity=0.1)
        elif np.random.random() < 0.5:
            ctx.sell(quantity=0.1)
