from datetime import datetime

from pydantic import BaseModel

from app.models.enums import Plan


class TrialOut(BaseModel):
    active: bool
    plan: Plan | None = None
    started_at: datetime | None = None
    ends_at: datetime | None = None
    days_left: int = 0


class LimitsOut(BaseModel):
    transactions_per_month: int
    team_members: int
    forecasts: bool
    anomalies: bool


class UsageOut(BaseModel):
    transactions_this_month: int
    team_members: int


class PlanOut(BaseModel):
    plan: Plan = Plan.FREE  # the plan the business is on
    effective_plan: Plan = Plan.FREE  # the plan that applies now (a trial overrides it)
    trial: TrialOut
    trial_available: bool
    limits: LimitsOut
    usage: UsageOut
