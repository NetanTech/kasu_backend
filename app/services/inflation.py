"""Inflation and real growth (PRD §13).

Real growth is nominal growth with the change in prices taken out:

    real = (1 + nominal) / (1 + inflation) - 1

Nominal growth is this period's revenue against the previous period, the same comparison the
overview makes. Inflation is the change in the consumer price index between the two periods' end
months. It needs a figure for both months in the same series. Nothing is estimated: when a figure
is missing, the result names the month that is missing.

Business-specific input inflation is the quantity-weighted change in purchase unit costs for
products bought in both this period and the previous one (what the business paid, not CPI).
"""

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CpiObservation
from app.services.analytics import LedgerView, change, money, previous_period

SERIES = "nbs_headline_cpi"
SERIES_LABEL = "NBS headline CPI"


class InflationError(Exception):
    pass


def month_start(d: date) -> date:
    return d.replace(day=1)


def _month_end(start: date) -> date:
    """The last day of the month that begins on `start`."""
    return (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def month_label(d: date) -> str:
    return d.strftime("%b %Y")


def _dec(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def index_for(db: Session, month: date) -> CpiObservation | None:
    return db.scalar(
        select(CpiObservation).where(
            CpiObservation.series == SERIES, CpiObservation.month == month_start(month)
        )
    )


def load_index(
    db: Session,
    month: date,
    index_value: Decimal,
    source: str,
    base_year: str,
    released_on: date,
) -> CpiObservation:
    """Record one month's figure. A month can only be loaded once.

    `base_year` is the base the index is measured against, as NBS publishes it (e.g. "2024=100").
    `released_on` is the day NBS published the figure. NBS publishes a month's index after the
    month ends, so a release on or before the month's last day is refused.
    """
    if index_value <= 0:
        raise InflationError("The index value must be more than zero")
    if not source.strip():
        raise InflationError("Say where the figure came from")
    if not base_year.strip():
        raise InflationError("Say which base year the index uses, for example 2024=100")
    start = month_start(month)
    if released_on <= _month_end(start):
        raise InflationError(
            f"The release date must be after {month_label(start)} ends, since NBS publishes "
            "a month's index after the month closes"
        )
    if index_for(db, start) is not None:
        raise InflationError(f"A figure for {month_label(start)} is already loaded")
    row = CpiObservation(
        series=SERIES,
        month=start,
        index_value=index_value,
        source=source.strip(),
        base_year=base_year.strip(),
        released_on=released_on,
    )
    db.add(row)
    db.flush()
    return row


def real_growth_pct(nominal_pct: Decimal, inflation_pct: Decimal) -> Decimal:
    real = ((Decimal(1) + nominal_pct / 100) / (Decimal(1) + inflation_pct / 100) - 1) * 100
    return real.quantize(Decimal("0.1"), ROUND_HALF_UP)


def inflation_from(
    db: Session,
    nominal_revenue_pct: Decimal | str | None,
    start: date,
    end: date,
) -> dict[str, Any]:
    """Inflation between the previous period and this one, and real revenue growth.

    `available` means the inflation figure is known. `real_revenue_growth_pct` is None when the
    previous period had no sales to grow from; the reason says so.
    """
    prev_start, prev_end = previous_period(start, end)
    from_month, to_month = month_start(prev_end), month_start(end)
    head = {
        "series": SERIES,
        "series_label": SERIES_LABEL,
        "from_month": from_month.strftime("%Y-%m"),
        "to_month": to_month.strftime("%Y-%m"),
    }
    if from_month == to_month:
        return {
            **head,
            "available": False,
            "reason": "Both periods fall in the same month, so prices can't be compared "
            "between them.",
        }

    before, after = index_for(db, from_month), index_for(db, to_month)
    missing = [
        month_label(m) for m, row in ((from_month, before), (to_month, after)) if row is None
    ]
    if missing:
        return {
            **head,
            "available": False,
            "reason": f"No {SERIES_LABEL} figure is loaded for {' or '.join(missing)}.",
        }

    if before.base_year != after.base_year:
        # A rebase changes what the index measures, so the two months aren't comparable.
        return {
            **head,
            "available": False,
            "reason": f"{month_label(from_month)} is on base {before.base_year} and "
            f"{month_label(to_month)} is on base {after.base_year}, so the prices can't be "
            "compared across the rebase.",
        }

    inflation = change(after.index_value, before.index_value)
    nominal = _dec(nominal_revenue_pct)
    result = {
        **head,
        "available": True,
        "reason": None,
        "basis": "calculated",
        "inflation_pct": str(inflation),
        "nominal_revenue_growth_pct": None if nominal is None else str(nominal),
        "real_revenue_growth_pct": None,
        "base_year": after.base_year,
        "released_on": after.released_on.isoformat(),
        "source": after.source,
    }
    if nominal is None:
        result["reason"] = (
            "Sales in the previous period were zero, so there is no growth to adjust."
        )
    else:
        result["real_revenue_growth_pct"] = str(real_growth_pct(nominal, inflation))
    return result


def input_inflation_from(view: LedgerView, start: date, end: date) -> dict[str, Any]:
    """Quantity-weighted purchase unit-cost inflation for this business (PRD §13.3)."""
    # Imported here to avoid a circular import with intelligence → inflation.
    from app.services.intelligence import input_cost_changes

    changes = input_cost_changes(view, start, end)
    head = {"period": {"start": start, "end": end}}
    if not changes:
        return {
            **head,
            "available": False,
            "reason": "No product was bought in both this period and the previous one, so "
            "input-cost inflation can't be measured yet.",
            "products": [],
        }

    total_qty = sum((c.qty_bought_now for c in changes), Decimal(0))
    weighted = sum((c.cost_change_pct * c.qty_bought_now for c in changes), Decimal(0)) / total_qty
    weighted = weighted.quantize(Decimal("0.1"), ROUND_HALF_UP)
    products = [
        {
            "product_id": c.product_id,
            "name": c.name,
            "unit_cost_now": str(money(c.unit_cost_now)),
            "unit_cost_before": str(money(c.unit_cost_before)),
            "cost_change_pct": str(c.cost_change_pct),
            "qty_bought_now": str(c.qty_bought_now),
            "selling_price_change_pct": (
                None if c.price_change_pct is None else str(c.price_change_pct)
            ),
        }
        for c in changes
    ]
    return {
        **head,
        "available": True,
        "reason": None,
        "basis": "calculated",
        "input_inflation_pct": str(weighted),
        "products": products,
    }
