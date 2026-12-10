"""What the REST routes receive: the wired services and the use cases built over them."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from papertrading.application.agent_reports import AgentReports
from papertrading.application.bots import BotService
from papertrading.application.guard import GuardService
from papertrading.application.replay import ReplayService
from papertrading.application.runs import CompareRuns, ListRuns
from papertrading.application.sweeps import SweepService
from papertrading.application.validate_holdout import ValidateOnHoldout
from papertrading.services import Services


@dataclass(frozen=True)
class ApiContext:
    services: Services
    guard: GuardService
    list_runs: ListRuns
    compare: CompareRuns
    holdout: ValidateOnHoldout
    reports: AgentReports | None = None
    bots: BotService | None = None
    sweeps: SweepService | None = None
    replay: ReplayService | None = None


def get_api(request: Request) -> ApiContext:
    api: ApiContext = request.app.state.api
    return api


ApiDep = Annotated[ApiContext, Depends(get_api)]
