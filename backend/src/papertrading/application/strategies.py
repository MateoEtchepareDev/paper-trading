"""U3: load a strategy and run it on the last stored candles, without saving a run."""

import asyncio
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from papertrading.application.guard import GuardService
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import (
    TIMEFRAME_MS,
    SandboxPort,
    StrategyStore,
    StrategySummary,
    StrategyVersion,
)
from papertrading.application.run_backtest import drive
from papertrading.application.runs import code_hash, invalid_request
from papertrading.bots.params import BOT_TYPES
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
    note: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


class ValidateStrategy:
    def __init__(
        self,
        market: MarketDataService,
        sandbox: SandboxPort,
        clock: Callable[[], int],
        guard: GuardService | None = None,
    ) -> None:
        self._market = market
        self._sandbox = sandbox
        self._clock = clock
        self._guard = guard if guard is not None else GuardService(None, market, clock)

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
        note: str | None = None
        cutoff = self._guard.cutoff_for(symbol, timeframe)
        if cutoff is not None and cutoff < end:
            end = cutoff - cutoff % step
            start = end - VALIDATE_CANDLES * step
            note = "validation uses candles before the holdout cutoff only"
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
            note=note,
        )


STRATEGY_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
BOT_NAME = re.compile(r"bot\.(" + "|".join(BOT_TYPES) + r")")
RESERVED_PREFIX = "bot."


def validate_name(name: str) -> None:
    if not STRATEGY_NAME.fullmatch(name) and not BOT_NAME.fullmatch(name):
        raise invalid_request(
            "name", "use 1 to 64 letters, digits, '_' or '-' (no '@'), for example momentum"
        )


def reject_reserved(name: str) -> None:
    """The built-in bots' versions are written by the app only (F21), never by save_strategy."""
    if name.startswith(RESERVED_PREFIX):
        raise invalid_request(
            "name",
            f"{name} is reserved for the built-in bots: save your own strategy under another "
            "name, for example my-grid; start the bots with start_bot",
        )


@dataclass(frozen=True)
class StrategyRef:
    name: str
    version: int | None


def parse_ref(ref: str) -> StrategyRef:
    """Parse "name" (latest version) or "name@3" (version 3)."""
    name, sep, version = ref.partition("@")
    validate_name(name)
    if not sep:
        return StrategyRef(name, None)
    if not (version.isascii() and version.isdigit()) or int(version) < 1:
        raise invalid_request(
            "strategy", "the version must be a number from 1, for example momentum@3"
        )
    return StrategyRef(name, int(version))


@dataclass(frozen=True)
class SaveResult:
    name: str
    version: int
    created: bool
    params: Mapping[str, object]
    warmup: int


@dataclass(frozen=True)
class ResolvedStrategy:
    name: str
    version: int
    code: str


@dataclass(frozen=True)
class StrategyDetail:
    version: StrategyVersion
    code: str
    params: Mapping[str, object]
    warmup: int


class StrategyService:
    """Saves named strategy versions and resolves "name" or "name@v" to code."""

    def __init__(
        self,
        store: StrategyStore,
        sandbox: SandboxPort,
        market: MarketDataService,
        clock: Callable[[], int],
        probe_symbol: str = "BTCUSDT",
    ) -> None:
        self._store = store
        self._sandbox = sandbox
        self._market = market
        self._clock = clock
        self._probe_symbol = probe_symbol

    async def _probe(self, code: str) -> tuple[dict[str, object], int]:
        info = await self._market.symbol_info(self._probe_symbol)
        session = await self._sandbox.open(code, {}, info, 0, [], {})
        try:
            return dict(session.params), session.warmup
        finally:
            await session.close()

    async def summaries(self) -> list[StrategySummary]:
        return await asyncio.to_thread(self._store.list)

    async def versions(self, name: str) -> list[StrategyVersion]:
        validate_name(name)
        found = await asyncio.to_thread(self._store.versions, name)
        if not found:
            raise _not_found(name)
        return found

    async def detail(self, name: str, version: int) -> StrategyDetail:
        validate_name(name)
        found = await asyncio.to_thread(self._store.get, name, version)
        if found is None:
            raise _not_found(f"{name}@{version}")
        code = await asyncio.to_thread(self._store.code_get, found.code_hash)
        if code is None:
            raise _missing_code(f"{name}@{version}")
        params, warmup = await self._probe(code)
        return StrategyDetail(found, code, params, warmup)

    async def save(
        self, name: str, code: str, note: str | None = None, *, system: bool = False
    ) -> SaveResult:
        validate_name(name)
        if not system:
            reject_reserved(name)
        params, warmup = await self._probe(code)
        digest = code_hash(code)
        latest = await asyncio.to_thread(self._store.get, name, None)
        if latest is not None and latest.code_hash == digest:
            return SaveResult(name, latest.version, False, params, warmup)
        await asyncio.to_thread(self._store.code_put, digest, code)
        version = await asyncio.to_thread(self._store.save, name, digest, note, self._clock())
        return SaveResult(name, version, True, params, warmup)

    async def resolve(self, ref: str) -> ResolvedStrategy:
        parsed = parse_ref(ref)
        found = await asyncio.to_thread(self._store.get, parsed.name, parsed.version)
        if found is None:
            raise _not_found(ref)
        code = await asyncio.to_thread(self._store.code_get, found.code_hash)
        if code is None:
            raise _missing_code(ref)
        return ResolvedStrategy(found.name, found.version, code)


def _not_found(ref: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="strategy_not_found",
            message=f"No strategy {ref}.",
            hint=(
                "save it with save_strategy first, or use the name without @version; "
                "the examples' code is in get_guide(include_examples=true)"
            ),
            location="strategy",
        )
    )


def _missing_code(ref: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="internal_error",
            message=f"The code of {ref} is missing from the store.",
            hint="save the strategy again",
        )
    )
