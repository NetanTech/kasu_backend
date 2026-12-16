"""Product analytics events and the §30 / D8 metrics report.

`recorded` means a confirmed ledger write (D8). Engagement rates use businesses activated in the
past 90 days as the denominator. Day N retention means active within days N to N+6. Numeric
targets are pilot placeholders until real cohorts exist.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AnalyticsEvent
from app.models.base import utcnow
from app.models.enums import AnalyticsEventName as E

# Pilot placeholders (D8). Not Nigerian SME benchmarks; revise after real cohorts.
TARGETS: dict[str, float] = {
    "first_import_within_7d": 0.60,  # of signups
    "first_dashboard_within_1d_of_import": 0.80,  # of businesses that imported
    "first_question_within_7d_of_dashboard": 0.50,  # of businesses with a dashboard
    "weekly_active": 0.40,  # of activated in the past 90 days
    "monthly_active": 0.60,
    "day_7_retention": 0.30,
    "day_30_retention": 0.20,
    "day_90_retention": 0.10,
    "habit_gate": 0.25,  # 3+ distinct days in each of weeks 3 and 4 after activation
}

ACTIVATED_WINDOW_DAYS = 90
MILESTONES = frozenset({E.SIGNUP, E.FIRST_IMPORT, E.FIRST_DASHBOARD, E.FIRST_QUESTION})


def emit(
    db: Session,
    business_id: uuid.UUID,
    event: E,
    *,
    user_id: uuid.UUID | None = None,
    properties: dict[str, Any] | None = None,
    source: str | None = None,
    occurred_at: datetime | None = None,
) -> AnalyticsEvent:
    """Append one event. Caller commits."""
    row = AnalyticsEvent(
        business_id=business_id,
        user_id=user_id,
        event=event,
        occurred_at=occurred_at or utcnow(),
        properties=properties,
        source=source,
    )
    db.add(row)
    db.flush()
    return row


def emit_once(
    db: Session,
    business_id: uuid.UUID,
    event: E,
    *,
    user_id: uuid.UUID | None = None,
    properties: dict[str, Any] | None = None,
    source: str | None = None,
) -> AnalyticsEvent | None:
    """Append a milestone only if this business has never recorded it."""
    if event not in MILESTONES:
        raise ValueError(f"{event} is not a once-only milestone")
    exists = db.scalar(
        select(AnalyticsEvent.id).where(
            AnalyticsEvent.business_id == business_id, AnalyticsEvent.event == event
        )
    )
    if exists is not None:
        return None
    return emit(db, business_id, event, user_id=user_id, properties=properties, source=source)


def emit_recorded(
    db: Session,
    business_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,
    source: str | None = None,
    properties: dict[str, Any] | None = None,
) -> AnalyticsEvent:
    return emit(db, business_id, E.RECORDED, user_id=user_id, source=source, properties=properties)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _day(dt: datetime) -> date:
    return _as_utc(dt).date()


def _pct(part: int, whole: int) -> float | None:
    if whole == 0:
        return None
    return round(part / whole, 4)


def _metric(value: float | None, target: float, *, unit: str = "rate") -> dict[str, Any]:
    return {
        "value": value,
        "target": target,
        "unit": unit,
        "met": None if value is None else value >= target,
        "pilot": True,
    }


def report(db: Session, *, as_of: datetime | None = None) -> dict[str, Any]:
    """Platform-wide §30 metrics vs D8 pilot targets. Call inside system scope."""
    as_of = _as_utc(as_of or utcnow())
    as_of_day = as_of.date()
    activated_since = as_of - timedelta(days=ACTIVATED_WINDOW_DAYS)

    events = list(db.scalars(select(AnalyticsEvent).order_by(AnalyticsEvent.occurred_at)))
    by_biz: dict[uuid.UUID, list[AnalyticsEvent]] = defaultdict(list)
    for ev in events:
        by_biz[ev.business_id].append(ev)

    signups = [b for b, rows in by_biz.items() if any(r.event == E.SIGNUP for r in rows)]
    # Activation = first confirmed recording (D8).
    activated_at: dict[uuid.UUID, datetime] = {}
    for bid, rows in by_biz.items():
        recorded = [r for r in rows if r.event == E.RECORDED]
        if recorded:
            activated_at[bid] = min(_as_utc(r.occurred_at) for r in recorded)

    recent_activated = {bid: when for bid, when in activated_at.items() if when >= activated_since}

    def first_at(bid: uuid.UUID, event: E) -> datetime | None:
        times = [_as_utc(r.occurred_at) for r in by_biz[bid] if r.event == event]
        return min(times) if times else None

    # Funnel rates
    import_ok = dashboard_ok = question_ok = 0
    import_eligible = len(signups)
    dashboard_eligible = question_eligible = 0
    for bid in signups:
        signed = first_at(bid, E.SIGNUP) or activated_at.get(bid)
        if signed is None:
            continue
        imp = first_at(bid, E.FIRST_IMPORT)
        if imp is not None and imp <= signed + timedelta(days=7):
            import_ok += 1
        if imp is not None:
            dashboard_eligible += 1
            dash = first_at(bid, E.FIRST_DASHBOARD)
            if dash is not None and dash <= imp + timedelta(days=1):
                dashboard_ok += 1
            if dash is not None:
                question_eligible += 1
                q = first_at(bid, E.FIRST_QUESTION)
                if q is not None and q <= dash + timedelta(days=7):
                    question_ok += 1

    # Active in a window: at least one `recorded` event with occurred_at in [start, end]
    def active_in(bid: uuid.UUID, start: datetime, end: datetime) -> bool:
        return any(
            start <= _as_utc(r.occurred_at) <= end for r in by_biz[bid] if r.event == E.RECORDED
        )

    week_start = as_of - timedelta(days=as_of.weekday())  # Monday 00:00-ish of this week
    week_start = datetime(week_start.year, week_start.month, week_start.day, tzinfo=UTC)
    week_end = week_start + timedelta(days=7) - timedelta(microseconds=1)
    month_start = datetime(as_of.year, as_of.month, 1, tzinfo=UTC)
    if as_of.month == 12:
        month_end = datetime(as_of.year + 1, 1, 1, tzinfo=UTC) - timedelta(microseconds=1)
    else:
        month_end = datetime(as_of.year, as_of.month + 1, 1, tzinfo=UTC) - timedelta(microseconds=1)

    denom = len(recent_activated)
    wau = sum(1 for bid in recent_activated if active_in(bid, week_start, min(week_end, as_of)))
    mau = sum(1 for bid in recent_activated if active_in(bid, month_start, min(month_end, as_of)))

    def day_n_retention(n: int) -> float | None:
        """Share of activated businesses that recorded again in days N..N+6 after activation."""
        eligible = []
        retained = 0
        for bid, when in activated_at.items():
            window_start = when.date() + timedelta(days=n)
            window_end = when.date() + timedelta(days=n + 6)
            if window_end > as_of_day:
                continue  # cohort not mature
            eligible.append(bid)
            start_dt = datetime(window_start.year, window_start.month, window_start.day, tzinfo=UTC)
            end_dt = datetime(
                window_end.year, window_end.month, window_end.day, 23, 59, 59, tzinfo=UTC
            )
            if active_in(bid, start_dt, end_dt):
                retained += 1
        return _pct(retained, len(eligible))

    # Habit gate: 3+ distinct days with a recorded event in each of weeks 3 and 4 after activation.
    habit_eligible = habit_ok = 0
    for bid, when in activated_at.items():
        # Week 1 starts on activation day; week 3 = days 14-20, week 4 = days 21-27.
        w3_start = when.date() + timedelta(days=14)
        w4_end = when.date() + timedelta(days=27)
        if w4_end > as_of_day:
            continue
        habit_eligible += 1
        rows = by_biz[bid]
        w3_end = when.date() + timedelta(days=20)
        w4_start = when.date() + timedelta(days=21)
        w3_days = {
            _day(r.occurred_at)
            for r in rows
            if r.event == E.RECORDED and w3_start <= _day(r.occurred_at) <= w3_end
        }
        w4_days = {
            _day(r.occurred_at)
            for r in rows
            if r.event == E.RECORDED and w4_start <= _day(r.occurred_at) <= w4_end
        }
        if len(w3_days) >= 3 and len(w4_days) >= 3:
            habit_ok += 1

    return {
        "as_of": as_of.isoformat(),
        "definitions": {
            "active": "at least one confirmed ledger write (`recorded`)",
            "activated": "first `recorded` event",
            "engagement_denominator": (
                f"businesses activated in the past {ACTIVATED_WINDOW_DAYS} days"
            ),
            "day_n_retention": "active within days N to N+6 after activation",
            "habit_gate": "3+ distinct recorded days in each of weeks 3 and 4 after activation",
            "targets": "pilot placeholders (D8)",
        },
        "counts": {
            "signups": len(signups),
            "activated": len(activated_at),
            "activated_in_window": denom,
            "events": len(events),
        },
        "metrics": {
            "first_import_within_7d": _metric(
                _pct(import_ok, import_eligible), TARGETS["first_import_within_7d"]
            ),
            "first_dashboard_within_1d_of_import": _metric(
                _pct(dashboard_ok, dashboard_eligible),
                TARGETS["first_dashboard_within_1d_of_import"],
            ),
            "first_question_within_7d_of_dashboard": _metric(
                _pct(question_ok, question_eligible),
                TARGETS["first_question_within_7d_of_dashboard"],
            ),
            "weekly_active": _metric(_pct(wau, denom), TARGETS["weekly_active"]),
            "monthly_active": _metric(_pct(mau, denom), TARGETS["monthly_active"]),
            "day_7_retention": _metric(day_n_retention(7), TARGETS["day_7_retention"]),
            "day_30_retention": _metric(day_n_retention(30), TARGETS["day_30_retention"]),
            "day_90_retention": _metric(day_n_retention(90), TARGETS["day_90_retention"]),
            "habit_gate": _metric(_pct(habit_ok, habit_eligible), TARGETS["habit_gate"]),
        },
    }
