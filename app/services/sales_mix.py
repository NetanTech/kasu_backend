"""Where and when sales happen: by channel, location, hour and weekday (PRD §10.2).

Only sales are counted, so the shares describe the revenue mix. Sales without a channel,
location or time go into a "Not recorded" row, so every breakdown adds up to 100%.
"""

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

from app.models import Transaction
from app.models.enums import TransactionKind
from app.services.analytics import LedgerView, Metric, money, pct
from app.services.normalization import normalize_key

K = TransactionKind
NOT_RECORDED = "Not recorded"
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _channel_label(channel: str | None) -> str:
    return channel.replace("_", " ").capitalize() if channel else NOT_RECORDED


def _location_key(t: Transaction) -> str | None:
    if not t.location:
        return None
    # Case and spacing don't make a different place: "ikeja" and "Ikeja " are one row.
    return normalize_key(t.location) or None


def _hour_key(t: Transaction) -> int | None:
    return t.occurred_time.hour if t.occurred_time else None


def _hour_label(t: Transaction) -> str:
    return f"{t.occurred_time.hour:02d}:00" if t.occurred_time else NOT_RECORDED


def _row(key: Any, label: str, amount: Decimal, count: int, total: Decimal) -> dict:
    return {
        "key": key,
        "label": label,
        "revenue": Metric(money(amount), "known").as_dict(),
        "transactions": count,
        "share": Metric(pct(amount, total) or Decimal(0), "calculated").as_dict(),
    }


def _group(
    sales: list[Transaction],
    total: Decimal,
    key_of: Callable[[Transaction], Any],
    label_of: Callable[[Transaction], str],
) -> list[dict]:
    amounts: dict[Any, Decimal] = {}
    counts: dict[Any, int] = {}
    labels: dict[Any, str] = {}
    for t in sales:
        key = key_of(t)
        # The first spelling seen becomes the label, so the output reads like the user's data.
        labels.setdefault(key, label_of(t))
        amounts[key] = amounts.get(key, Decimal(0)) + t.amount_minor
        counts[key] = counts.get(key, 0) + 1
    return [_row(k, labels[k], amounts[k], counts[k], total) for k in amounts]


def _by_revenue(rows: list[dict]) -> list[dict]:
    """Biggest first; "Not recorded" last."""
    return sorted(rows, key=lambda r: (r["key"] is None, -Decimal(r["revenue"]["value"])))


def _by_position(rows: list[dict]) -> list[dict]:
    """In time order (hour of day or day of week); "Not recorded" last."""
    return sorted(rows, key=lambda r: (r["key"] is None, r["key"] or 0))


def sales_mix_from(view: LedgerView, start: date, end: date) -> dict:
    sales = [t for t in view.between(start, end) if t.kind == K.SALE]
    total = Decimal(sum(t.amount_minor for t in sales))
    return {
        "period": {"start": start, "end": end},
        "total_sales": Metric(money(total), "known").as_dict(),
        "sales_count": len(sales),
        "by_channel": _by_revenue(
            _group(sales, total, lambda t: t.channel, lambda t: _channel_label(t.channel))
        ),
        "by_location": _by_revenue(
            _group(sales, total, _location_key, lambda t: t.location or NOT_RECORDED)
        ),
        "by_hour": _by_position(_group(sales, total, _hour_key, _hour_label)),
        "by_weekday": _by_position(
            _group(
                sales,
                total,
                lambda t: t.occurred_on.weekday(),
                lambda t: WEEKDAYS[t.occurred_on.weekday()],
            )
        ),
    }
