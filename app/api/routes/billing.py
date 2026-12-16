"""Plan and trial (PRD §29). Owners only: plan and billing are business settings."""

import math
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import BusinessContext, require
from app.core.db import get_db
from app.models.enums import Permission, Plan
from app.schemas.billing import LimitsOut, PlanOut, TrialOut, UsageOut
from app.services.billing import (
    BillingError,
    effective_plan,
    plan_and_limits,
    start_trial,
    subscription,
    team_size,
    transactions_this_month,
    trial_active,
    utc_now,
)

router = APIRouter(prefix="/businesses/{business_id}/plan", tags=["billing"])


def _out(db: Session, business_id: uuid.UUID, now: datetime) -> PlanOut:
    sub = subscription(db, business_id)
    plan, limits = plan_and_limits(db, business_id, now)
    active = trial_active(sub, now)
    days_left = math.ceil((sub.trial_ends_at - now).total_seconds() / 86400) if active else 0
    return PlanOut(
        plan=sub.plan,
        effective_plan=effective_plan(sub, now),
        trial=TrialOut(
            active=active,
            plan=plan if active else None,
            started_at=sub.trial_started_at,
            ends_at=sub.trial_ends_at,
            days_left=days_left,
        ),
        trial_available=sub.trial_started_at is None and sub.plan == Plan.FREE,
        limits=LimitsOut(
            transactions_per_month=limits.transactions_per_month,
            team_members=limits.team_members,
            forecasts=limits.forecasts,
            anomalies=limits.anomalies,
        ),
        usage=UsageOut(
            transactions_this_month=transactions_this_month(db, business_id, now),
            team_members=team_size(db, business_id, now),
        ),
    )


@router.get("", response_model=PlanOut)
def get_plan(
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> PlanOut:
    out = _out(db, ctx.id, utc_now())
    db.commit()  # keeps the default Free row created on first read
    return out


@router.post("/trial", response_model=PlanOut, status_code=status.HTTP_201_CREATED)
def begin_trial(
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> PlanOut:
    now = utc_now()
    try:
        start_trial(db, ctx.id, now)
    except BillingError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, exc.message) from None
    db.commit()
    return _out(db, ctx.id, now)
