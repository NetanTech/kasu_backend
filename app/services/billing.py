"""Plans, limits and trials (PRD §29).

The PRD gives each plan's price and target customer, not its limits. The numbers in PLAN_LIMITS
are proposals. Change them here and every check follows. Payments aren't wired yet, so plans
change through the operator command (`python -m app.jobs.set_plan`), and a trial is the only
self-service change.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import BusinessMember, Invitation, Subscription, Transaction
from app.models.enums import Plan, TransactionStatus


@dataclass(frozen=True)
class Limits:
    transactions_per_month: int  # recorded this calendar month, voided ones not counted
    team_members: int  # members plus pending invitations
    forecasts: bool
    anomalies: bool


PLAN_LIMITS: dict[Plan, Limits] = {
    Plan.FREE: Limits(transactions_per_month=150, team_members=2, forecasts=False, anomalies=False),
    Plan.STARTER: Limits(1_000, team_members=4, forecasts=False, anomalies=True),
    Plan.GROWTH: Limits(5_000, team_members=10, forecasts=True, anomalies=True),
    Plan.BUSINESS: Limits(25_000, team_members=30, forecasts=True, anomalies=True),
    Plan.ACCOUNTANT: Limits(25_000, team_members=50, forecasts=True, anomalies=True),
}

TRIAL_PLAN = Plan.GROWTH
TRIAL_DAYS = 14


class BillingError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def utc_now() -> datetime:
    return datetime.now(UTC)


def subscription(db: Session, business_id: uuid.UUID) -> Subscription:
    sub = db.scalar(select(Subscription).where(Subscription.business_id == business_id))
    if sub is None:
        sub = Subscription(business_id=business_id, plan=Plan.FREE)
        db.add(sub)
        db.flush()
    return sub


def trial_active(sub: Subscription, now: datetime) -> bool:
    return sub.trial_ends_at is not None and now < sub.trial_ends_at


def effective_plan(sub: Subscription, now: datetime) -> Plan:
    """A running trial gives its plan. When it ends, the business is back on its own plan."""
    return TRIAL_PLAN if trial_active(sub, now) else sub.plan


def month_start(now: datetime) -> datetime:
    """Start of the current calendar month in the business timezone, as UTC."""
    local = now.astimezone(ZoneInfo(get_settings().brief_timezone))
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def transactions_this_month(db: Session, business_id: uuid.UUID, now: datetime) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Transaction)
            .where(
                Transaction.business_id == business_id,
                Transaction.status != TransactionStatus.VOIDED,
                Transaction.created_at >= month_start(now),
            )
        )
        or 0
    )


def team_size(db: Session, business_id: uuid.UUID, now: datetime) -> int:
    members = db.scalar(
        select(func.count())
        .select_from(BusinessMember)
        .where(BusinessMember.business_id == business_id)
    )
    pending = db.scalar(
        select(func.count())
        .select_from(Invitation)
        .where(
            Invitation.business_id == business_id,
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
            Invitation.expires_at > now,
        )
    )
    return (members or 0) + (pending or 0)


def plan_and_limits(db: Session, business_id: uuid.UUID, now: datetime | None = None):
    now = now or utc_now()
    plan = effective_plan(subscription(db, business_id), now)
    return plan, PLAN_LIMITS[plan]


def _refuse(plan: Plan, message: str, limit: object, used: object) -> HTTPException:
    return HTTPException(
        status.HTTP_402_PAYMENT_REQUIRED,
        {
            "message": message,
            "plan": plan.value,
            "limit": limit,
            "used": used,
            "hint": "Upgrade the plan to continue.",
        },
    )


def require_transactions(
    db: Session, business_id: uuid.UUID, adding: int, now: datetime | None = None
) -> None:
    """Refuse if recording `adding` more transactions would pass this month's limit."""
    now = now or utc_now()
    plan, limits = plan_and_limits(db, business_id, now)
    used = transactions_this_month(db, business_id, now)
    if used + adding > limits.transactions_per_month:
        raise _refuse(
            plan,
            "This month's transaction limit for your plan is reached",
            limits.transactions_per_month,
            used,
        )


def require_team_seat(db: Session, business_id: uuid.UUID, now: datetime | None = None) -> None:
    now = now or utc_now()
    plan, limits = plan_and_limits(db, business_id, now)
    used = team_size(db, business_id, now)
    if used + 1 > limits.team_members:
        raise _refuse(plan, "Your plan's team size is reached", limits.team_members, used)


def require_feature(
    db: Session, business_id: uuid.UUID, feature: str, now: datetime | None = None
) -> None:
    """`feature` is a Limits flag: "forecasts" or "anomalies"."""
    plan, limits = plan_and_limits(db, business_id, now)
    if not getattr(limits, feature):
        raise _refuse(plan, f"{feature.capitalize()} need a higher plan", None, None)


def start_trial(db: Session, business_id: uuid.UUID, now: datetime | None = None) -> Subscription:
    """A trial of TRIAL_PLAN for TRIAL_DAYS. Once per business, and only from the Free plan."""
    now = now or utc_now()
    sub = subscription(db, business_id)
    if sub.trial_started_at is not None:
        raise BillingError(409, "This business has already used its trial")
    if sub.plan != Plan.FREE:
        raise BillingError(409, "This business is already on a paid plan")
    sub.trial_started_at = now
    sub.trial_ends_at = now + timedelta(days=TRIAL_DAYS)
    return sub


def set_plan(db: Session, business_id: uuid.UUID, plan: Plan) -> Subscription:
    """Operator action. Not reachable from the API."""
    sub = subscription(db, business_id)
    sub.plan = plan
    return sub
