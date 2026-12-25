from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.deps import BusinessContext, require
from app.core.clock import local_today
from app.core.db import get_db
from app.models.enums import AnalyticsEventName, Permission
from app.services import analytics
from app.services.anomalies import anomalies_from
from app.services.billing import require_feature
from app.services.customers import customers_from
from app.services.data_quality import data_quality, utc_today
from app.services.forecasting import forecast_from
from app.services.inflation import inflation_from, input_inflation_from
from app.services.intelligence import build_snapshot, health_from, insights_from
from app.services.inventory import inventory_from
from app.services.product_metrics import emit_once
from app.services.reports import dashboard, public, weekly_brief
from app.services.sales_mix import sales_mix_from

router = APIRouter(prefix="/businesses/{business_id}/analytics", tags=["analytics"])
intel_router = APIRouter(prefix="/businesses/{business_id}", tags=["intelligence"])

MAX_RANGE_DAYS = 366 * 3


def _range(start: date | None, end: date | None) -> tuple[date, date]:
    """Default: the current calendar month to date."""
    end = end or local_today()
    start = start or end.replace(day=1)
    if start > end:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "start must be before end")
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Date range is too long")
    return start, end


@router.get("/inflation")
def inflation_view(
    start: date | None = None,
    end: date | None = None,
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """CPI real revenue growth plus this business's paid input-cost inflation (PRD §13).
    CPI is available only when both months are loaded; input costs need purchases of the same
    products in both periods."""
    s, e = _range(start, end)
    o = analytics.overview(db, ctx.id, s, e)
    view = analytics.LedgerView(db, ctx.id, e, include_provisional)
    return {
        **inflation_from(db, o["change_vs_previous_pct"]["revenue"], s, e),
        "input_costs": input_inflation_from(view, s, e),
    }


@router.get("/overview")
def overview(
    start: date | None = None,
    end: date | None = None,
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """Revenue, profit, cash flow and business-vs-personal for a period, with confidence."""
    s, e = _range(start, end)
    return {
        "currency": ctx.business.currency,
        **analytics.overview(db, ctx.id, s, e, include_provisional),
    }


@router.get("/trends")
def trends(
    start: date | None = None,
    end: date | None = None,
    granularity: Literal["day", "week", "month"] = "month",
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    if start is None:
        end = end or local_today()
        start = (end.replace(day=1) - timedelta(days=150)).replace(day=1)  # ~6 months
    s, e = _range(start, end)
    if granularity == "day" and (e - s).days > 120:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Use week or month for long ranges"
        )
    return {
        "currency": ctx.business.currency,
        **analytics.trends(db, ctx.id, s, e, granularity, include_provisional),
    }


@router.get("/products")
def products(
    start: date | None = None,
    end: date | None = None,
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    s, e = _range(start, end)
    return {
        "currency": ctx.business.currency,
        **analytics.product_performance(db, ctx.id, s, e, include_provisional),
    }


@router.get("/expenses")
def expenses(
    start: date | None = None,
    end: date | None = None,
    include_provisional: bool = Query(default=False),
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    s, e = _range(start, end)
    return {
        "currency": ctx.business.currency,
        **analytics.expense_breakdown(db, ctx.id, s, e, include_provisional),
    }


@router.get("/expense-summary")
def expense_summary(
    start: date | None = None,
    end: date | None = None,
    include_provisional: bool = Query(default=False),
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """Business, personal and owner-withdrawal spending for the period, each with the
    previous period's amount and the change."""
    s, e = _range(start, end)
    return {
        "currency": ctx.business.currency,
        **analytics.expense_summary(db, ctx.id, s, e, include_provisional),
    }


@router.get("/inventory")
def inventory(
    as_of: date | None = None,
    window_days: int = Query(default=30, ge=7, le=180),
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """Estimated stock, days of stock left, fast/slow/dead stock and reorder suggestions."""
    as_of = as_of or local_today()
    view = analytics.LedgerView(db, ctx.id, as_of)
    return {
        "currency": ctx.business.currency,
        **public(
            inventory_from(
                view, as_of, window_days, low_stock_days=ctx.business.alert_low_stock_days
            )
        ),
    }


@router.get("/customers")
def customers(
    start: date | None = None,
    end: date | None = None,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """New vs returning, top customers, dormant customers, concentration and who owes you."""
    s, e = _range(start, end)
    view = analytics.LedgerView(db, ctx.id, e)
    return {"currency": ctx.business.currency, **customers_from(view, s, e)}


@router.get("/data-quality")
def data_quality_view(
    start: date | None = None,
    end: date | None = None,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """How clean this business's records are: unresolved and unconfirmed records, and how
    often critical fields had to be corrected. Default: the last 90 days."""
    end = end or utc_today()
    s, e = _range(start or end - timedelta(days=89), end)
    return data_quality(db, ctx.id, s, e)


@router.get("/sales-mix")
def sales_mix(
    start: date | None = None,
    end: date | None = None,
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """Where and when sales happen: by channel, location, hour of day and weekday (PRD §10.2)."""
    s, e = _range(start, end)
    view = analytics.LedgerView(db, ctx.id, e, include_provisional)
    return {"currency": ctx.business.currency, **sales_mix_from(view, s, e)}


@router.get("/forecast")
def forecast(
    as_of: date | None = None,
    horizon_months: int = Query(default=3, ge=1, le=6),
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """Revenue trend and stock run-out, as ranges labelled Forecast (PRD §24). Only past data
    is used; each part says when it declined and why."""
    require_feature(db, ctx.id, "forecasts")
    as_of = as_of or local_today()
    view = analytics.LedgerView(db, ctx.id, as_of, include_provisional)
    return {"currency": ctx.business.currency, **forecast_from(view, as_of, horizon_months)}


@router.get("/anomalies")
def anomalies(
    start: date | None = None,
    end: date | None = None,
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """Sales and expense categories that moved far from the business's own history (PRD §10.4).
    Each flag carries its evidence and a confidence level; thin history gets no flags."""
    require_feature(db, ctx.id, "anomalies")
    s, e = _range(start, end)
    view = analytics.LedgerView(db, ctx.id, e, include_provisional)
    return {"currency": ctx.business.currency, **anomalies_from(view, s, e)}


# ------------------------------------------------------------------ intelligence


@intel_router.get("/insights")
def insights(
    start: date | None = None,
    end: date | None = None,
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """Alerts and recommendations: what happened, why, evidence, what to consider."""
    s, e = _range(start, end)
    snap = build_snapshot(analytics.LedgerView(db, ctx.id, e, include_provisional), s, e)
    emit_once(db, ctx.id, AnalyticsEventName.FIRST_QUESTION, user_id=ctx.user.id, source="insights")
    db.commit()
    return {
        "period": {"start": s, "end": e},
        "insights": [i.as_dict() for i in insights_from(snap)],
    }


@intel_router.get("/health-score")
def health_score(
    start: date | None = None,
    end: date | None = None,
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    s, e = _range(start, end)
    snap = build_snapshot(analytics.LedgerView(db, ctx.id, e, include_provisional), s, e)
    return health_from(snap)


@intel_router.get("/brief")
def brief(
    week_ending: date | None = None,
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """Weekly Business Brief: the 7 days ending `week_ending` (default today)."""
    return {
        "currency": ctx.business.currency,
        **weekly_brief(
            db, ctx.id, ctx.business.name, week_ending or local_today(), include_provisional
        ),
    }


@intel_router.get("/dashboard")
def dashboard_view(
    start: date | None = None,
    end: date | None = None,
    include_provisional: bool = False,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> dict:
    """Everything the main dashboard needs in one call (PRD §21)."""
    s, e = _range(start, end)
    emit_once(
        db, ctx.id, AnalyticsEventName.FIRST_DASHBOARD, user_id=ctx.user.id, source="dashboard"
    )
    db.commit()
    return {"currency": ctx.business.currency, **dashboard(db, ctx.id, s, e, include_provisional)}
