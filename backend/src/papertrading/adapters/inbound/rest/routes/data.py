"""U2: stored candle datasets and downloads from the exchange."""

from dataclasses import asdict

from fastapi import APIRouter

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.schemas import DatasetOut, DownloadIn, DownloadOut
from papertrading.application.times import parse_time

router = APIRouter()


@router.get("/data", response_model=list[DatasetOut], summary="Stored candle datasets")
def list_data(api: ApiDep) -> list[DatasetOut]:
    return [DatasetOut(**asdict(dataset)) for dataset in api.services.market.list()]


@router.post(
    "/data/download",
    response_model=DownloadOut,
    summary="Download and store candles for a symbol, timeframe and period",
)
async def download_data(api: ApiDep, body: DownloadIn) -> DownloadOut:
    report = await api.services.market.download(
        body.symbol,
        body.timeframe,
        parse_time(body.start, "start"),
        parse_time(body.end, "end"),
    )
    return DownloadOut(
        symbol=body.symbol,
        timeframe=body.timeframe,
        start=report.start,
        end=report.end,
        downloaded=report.downloaded,
        already_stored=report.already_stored,
        gaps=[list(gap) for gap in report.gaps],
        warnings=report.warnings,
    )
