from pt_sdk import Context, Strategy


class LookaheadProbe(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        frame = ctx.df()
        ctx.log(
            f"{len(ctx.close)}|{float(ctx.close[-1])!r}|{frame.index[-1].isoformat()}"
            f"|{ctx.time}|{len(frame)}|{float(frame['close'].iloc[-1])!r}"
        )
