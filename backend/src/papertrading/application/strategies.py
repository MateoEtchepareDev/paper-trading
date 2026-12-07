"""U3: load a strategy and run it on the last stored candles, without saving a run."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS, SandboxPort
from papertrading.application.run_backtest import drive, invalid_request
from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.fees import FeeSchedule

VALIDATE_CANDLES = 300
VALIDATE_QUOTE = Decimal("10000")
REJECTED_SHOWN = 5


@dataclass(frozen=True)
class ValidationResult:
    params: Mapping[str, object] = field(default_factory=dict[str, object])
    warmup: int = 0
    bars: int = 0
    intents: int = 0
    rejected: list[ErrorInfo] = field(default_factory=list[ErrorInfo])
    error: ErrorInfo | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


class ValidateStrategy:
    def __init__(
        self,
        market: MarketDataService,
        sandbox: SandboxPort,
        clock: Callable[[], int],
    ) -> None:
        self._market = market
        self._sandbox = sandbox
        self._clock = clock

    async def execute(
        self,
        code: str,
        symbol: str,
        timeframe: str,
        params: Mapping[str, object] | None = None,
    ) -> ValidationResult:
        if timeframe not in TIMEFRAME_MS:
            raise invalid_request(
                "timeframe", f"timeframe must be one of {', '.join(TIMEFRAME_MS)}"
            )
        info = await self._market.symbol_info(symbol)
        symbols = await self._market.symbols()
        fees = (await self._market.fees()).get(symbol, FeeSchedule())
        step = TIMEFRAME_MS[timeframe]
        now = self._clock()
        end = now - now % step
        start = end - VALIDATE_CANDLES * step
        await self._market.download(symbol, timeframe, start, end)
        candles = self._market.load(symbol, timeframe, start, end).candles[-VALIDATE_CANDLES:]
        if not candles:
            raise DomainError(
                ErrorInfo(
                    code="no_data",
                    message="No candles are stored for validation.",
                    hint=f"call download_data for {symbol} {timeframe} first",
                )
            )
        settings = BacktestSettings(
            symbol=symbol,
            initial_balances={info.quote_asset: VALIDATE_QUOTE, info.base_asset: Decimal(0)},
            fees=fees,
        )
        engine = Engine(settings, symbols)
        session = await self._sandbox.open(code, params or {}, info, 0, [], {})
        error: ErrorInfo | None = None
        intents = 0
        try:
            intents = await drive(session, engine, candles, [])
        except DomainError as exc:
            error = exc.info
        finally:
            await session.close()
        return ValidationResult(
            params=session.params,
            warmup=session.warmup,
            bars=len(candles),
            intents=intents,
            rejected=engine.rejected[:REJECTED_SHOWN],
            error=error,
        )
