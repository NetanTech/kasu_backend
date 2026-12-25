"""Forecasts (PRD §24): revenue and stock run-out, shown as ranges and labelled Forecast.

A forecast is only produced when the history supports it. When it doesn't, the response says so
and says why, instead of projecting from too little.

* Revenue: a straight-line trend through the last REVENUE_LOOKBACK_MONTHS whole months with
  recorded activity. The range is an approximate INTERVAL_Z prediction band (about 80%).
* Stock run-out: each product's recent weekly sales pace. The fast and slow ends of the range
  come from the middle half of the weekly rates, so a steady seller gets a tight range.

Forecasts only look at whole past months and past sales; they don't model seasons, price changes
or new products. That limit is stated in every response.
"""

import math
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.models import Business
from app.models.enums import TransactionKind
from app.services.analytics import Confidence, LedgerView, Metric, money
from app.services.inventory import inventory_from

K = TransactionKind

REVENUE_LOOKBACK_MONTHS = 12
MIN_REVENUE_MONTHS = 6  # months with recorded activity before a revenue trend is projected
HIGH_CONFIDENCE_MONTHS = 12
INTERVAL_Z = 1.28  # about an 80% range
MAX_HALF_WIDTH_RATIO = 1.0  # a range wider than the forecast itself isn't useful

STOCK_WEEKS = 8
MIN_SALES_WEEKS = 4  # weeks (of STOCK_WEEKS) with any sale before a run-out is projected

LIMITS = (
    "Forecasts use only past sales and assume the near future looks like the recent past. "
    "They don't model seasons, price changes or new products."
)


def _month_index(d: date) -> int:
    return d.year * 12 + d.month - 1


def _month_start(idx: int) -> date:
    return date(idx // 12, idx % 12 + 1, 1)


def _money_str(value: float) -> Decimal:
    return money(Decimal(str(round(value, 2))))


def _quantile(values: list[Decimal], q: float) -> Decimal:
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * Decimal(str(pos - lo))


# --------------------------------------------------------------------------- revenue


def revenue_forecast(view: LedgerView, as_of: date, horizon: int) -> dict:
    current = _month_index(as_of)
    history = [current - k for k in range(REVENUE_LOOKBACK_MONTHS, 0, -1)]
    first = history[0]

    revenue: dict[int, Decimal] = defaultdict(Decimal)
    seen: set[int] = set()
    for t in view.txns:
        idx = _month_index(t.occurred_on)
        if first <= idx < current:
            seen.add(idx)
            if t.kind == K.SALE:
                revenue[idx] += t.amount_minor

    active = [i for i in history if i in seen]
    meta: dict[str, Any] = {
        "method": "Straight-line trend through recent monthly revenue, with an about 80% range.",
        "lookback_months": REVENUE_LOOKBACK_MONTHS,
        "history_months": len(active),
        "required_months": MIN_REVENUE_MONTHS,
    }
    if len(active) < MIN_REVENUE_MONTHS:
        return {
            **meta,
            "status": "not_enough_history",
            "reason": (
                f"A revenue forecast needs at least {MIN_REVENUE_MONTHS} months with recorded "
                f"activity in the last {REVENUE_LOOKBACK_MONTHS}. This business has "
                f"{len(active)}."
            ),
            "months": [],
        }

    n = len(active)
    xs = [float(i) for i in active]
    ys = [float(revenue.get(i, 0)) for i in active]
    xbar, ybar = sum(xs) / n, sum(ys) / n
    sxx = sum((x - xbar) ** 2 for x in xs)
    slope = sum((x - xbar) * (y - ybar) for x, y in zip(xs, ys, strict=True)) / sxx
    intercept = ybar - slope * xbar
    sse = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys, strict=True))
    se = math.sqrt(sse / (n - 2))

    months = []
    for k in range(1, horizon + 1):
        x = float(current + k)
        point = intercept + slope * x
        half = INTERVAL_Z * se * math.sqrt(1 + 1 / n + (x - xbar) ** 2 / sxx)
        if point <= 0:
            return {
                **meta,
                "status": "declined",
                "reason": "The trend would take revenue below zero, so no range is projected.",
                "months": [],
            }
        if half > MAX_HALF_WIDTH_RATIO * point:
            return {
                **meta,
                "status": "declined",
                "reason": (
                    "Monthly revenue has swung too much to project a reliable range. "
                    "Recording sales consistently will make the next forecast possible."
                ),
                "months": [],
            }
        months.append(
            {
                "month": _month_start(current + k).strftime("%Y-%m"),
                "period_start": _month_start(current + k),
                "low": Metric(_money_str(max(point - half, 0)), "forecast").as_dict(),
                "expected": Metric(_money_str(point), "forecast").as_dict(),
                "high": Metric(_money_str(point + half), "forecast").as_dict(),
            }
        )

    slope_pct = slope / ybar * 100 if ybar > 0 else 0.0
    trend = "flat" if abs(slope_pct) < 2 else ("rising" if slope_pct > 0 else "falling")
    conf = Confidence(level="high" if n >= HIGH_CONFIDENCE_MONTHS else "medium")
    conf.reasons.append(f"Based on {n} months of recorded sales.")
    if n < HIGH_CONFIDENCE_MONTHS:
        conf.reasons.append(
            f"Fewer than {HIGH_CONFIDENCE_MONTHS} months of history, so the range is wider."
        )
    conf.reasons.append(LIMITS)
    return {
        **meta,
        "status": "ok",
        "reason": None,
        "trend": trend,
        "monthly_change_pct": f"{slope_pct:.1f}",
        "months": months,
        "confidence": conf.as_dict(),
    }


# --------------------------------------------------------------------------- stock run-out


@dataclass
class _Declined:
    name: str
    reason: str


def _weekly_sales(view: LedgerView, as_of: date) -> dict[uuid.UUID, list[Decimal]]:
    """Quantity sold per product in each of the last STOCK_WEEKS weeks. Index 0 is the most
    recent week (the 7 days ending on as_of)."""
    weekly: dict[uuid.UUID, list[Decimal]] = defaultdict(lambda: [Decimal(0)] * STOCK_WEEKS)
    for t in view.txns:
        if t.kind != K.SALE or t.product_id is None or not t.quantity:
            continue
        age = (as_of - t.occurred_on).days
        if 0 <= age < 7 * STOCK_WEEKS:
            weekly[t.product_id][age // 7] += t.quantity
    return weekly


def _run_out(item, weekly: list[Decimal], as_of: date) -> dict:
    daily = [w / 7 for w in weekly]
    expected_rate = sum(daily, Decimal(0)) / len(daily)
    low_rate = _quantile(daily, 0.25)
    high_rate = _quantile(daily, 0.75)
    fast_rate = max(high_rate, expected_rate)
    slow_rate = min(low_rate, expected_rate)
    on_hand = item.on_hand

    def when(rate: Decimal) -> tuple[int, date] | None:
        if rate <= 0:
            return None
        days = int((on_hand / rate).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        return days, as_of + timedelta(days=days)

    earliest, expected, latest = when(fast_rate), when(expected_rate), when(slow_rate)
    sales_weeks = sum(1 for w in weekly if w > 0)
    conf = Confidence(
        level="high" if item.stock_basis == "known" and sales_weeks >= 6 else "medium"
    )
    if item.stock_basis != "known":
        conf.reasons.append(
            "Stock is estimated from recorded purchases and sales, not a recent count."
        )
    conf.reasons.append(f"Sales in {sales_weeks} of the last {STOCK_WEEKS} weeks.")
    conf.reasons.append(LIMITS)
    row = {
        "product_id": item.product_id,
        "name": item.name,
        "unit": item.unit,
        "estimated_on_hand": str(on_hand.quantize(Decimal("0.01"))),
        "daily_sales": {
            "low": str(slow_rate.quantize(Decimal("0.01"))),
            "expected": str(expected_rate.quantize(Decimal("0.01"))),
            "high": str(fast_rate.quantize(Decimal("0.01"))),
        },
        "run_out": {
            "earliest": earliest[1] if earliest else None,
            "expected": expected[1] if expected else None,
            # None means no run-out at the slowest recent pace.
            "latest": latest[1] if latest else None,
        },
        "days_left": {
            "earliest": earliest[0] if earliest else None,
            "expected": expected[0] if expected else None,
            "latest": latest[0] if latest else None,
        },
        "stock_basis": item.stock_basis,
        "basis": "forecast",
        "confidence": conf.as_dict(),
    }
    return row


def stock_forecast(view: LedgerView, as_of: date) -> dict:
    business = view.db.get(Business, view.business_id)
    low_stock_days = business.alert_low_stock_days if business else 16
    items = inventory_from(view, as_of, low_stock_days=low_stock_days)["_items"]
    weekly = _weekly_sales(view, as_of)
    rows: list[dict] = []
    declined: list[_Declined] = []
    for item in items:
        if item.status == "unknown":
            declined.append(
                _Declined(item.name, "Stock can't be estimated: no purchases or count recorded.")
            )
            continue
        if item.on_hand <= 0:
            declined.append(_Declined(item.name, "Already out of stock, so no run-out applies."))
            continue
        sales = weekly.get(item.product_id, [Decimal(0)] * STOCK_WEEKS)
        weeks_with_sales = sum(1 for w in sales if w > 0)
        if weeks_with_sales < MIN_SALES_WEEKS:
            declined.append(
                _Declined(
                    item.name,
                    f"Sold in only {weeks_with_sales} of the last {STOCK_WEEKS} weeks; "
                    f"at least {MIN_SALES_WEEKS} are needed to project a run-out.",
                )
            )
            continue
        rows.append(_run_out(item, sales, as_of))

    rows.sort(key=lambda r: (r["run_out"]["expected"], r["name"]))
    return {
        "status": "ok" if rows else "not_enough_history",
        "reason": None
        if rows
        else "No product has enough sales history and known stock to project a run-out.",
        "items": rows,
        "declined": [{"name": d.name, "reason": d.reason} for d in declined],
    }


# --------------------------------------------------------------------------- entry point


def forecast_from(view: LedgerView, as_of: date, horizon: int = 3) -> dict:
    return {
        "as_of": as_of,
        "horizon_months": horizon,
        "revenue": revenue_forecast(view, as_of, horizon),
        "stock": stock_forecast(view, as_of),
    }
