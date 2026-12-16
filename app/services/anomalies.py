"""Anomaly detection (PRD §10.4, §24): flag sales and expense categories that move far from the
business's own history.

The business is compared with itself, not with a benchmark:

* The baseline is the BASELINE_MONTHS whole calendar months before the period. Only months in
  which the business recorded anything count, so a quiet month doesn't look like a drop.
* Each month's total becomes a daily rate, so a 31-day month and a 10-day period compare fairly.
* A flag needs both: an unusual deviation (robust z-score) and a material one (relative and in
  naira). Thin history produces no flags at all; the response says why instead.

Tunable thresholds are at the top. Every flag carries its evidence and a confidence level.
"""

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from app.models.enums import TransactionKind
from app.services.analytics import Confidence, LedgerView, Metric, change, money
from app.services.intelligence import naira

K = TransactionKind

BASELINE_MONTHS = 6
MIN_HISTORY_MONTHS = 3  # active baseline months needed before anything is judged
HIGH_CONFIDENCE_MONTHS = 6
Z_THRESHOLD = Decimal("3")  # how many robust standard deviations from normal
HIGH_CONFIDENCE_Z = Decimal("4")
MIN_CHANGE_PCT = Decimal("25")  # and at least this far from the usual figure...
MIN_CHANGE_MINOR = 500_000  # ...and at least ₦5,000 away from it
SPREAD_FLOOR = Decimal("0.1")  # never treat a spread below 10% of the usual rate as normal

SALES: tuple[str, str] = ("sales", "")


@dataclass(frozen=True)
class _Baseline:
    start: date
    end: date
    active: list[tuple[int, int]]  # (year, month) keys that had any activity


def _month_key(d: date) -> tuple[int, int]:
    return d.year, d.month


def baseline_months(start: date) -> list[tuple[date, date]]:
    """The BASELINE_MONTHS whole calendar months before the month containing `start`, oldest
    first. The month `start` falls in is excluded because it may be partial."""
    months: list[tuple[date, date]] = []
    cursor = start.replace(day=1)
    for _ in range(BASELINE_MONTHS):
        prev_end = cursor - timedelta(days=1)
        prev_start = prev_end.replace(day=1)
        months.append((prev_start, prev_end))
        cursor = prev_start
    return list(reversed(months))


def _subject(t: Any) -> tuple[str, str] | None:
    if t.kind == K.SALE:
        return SALES
    if t.kind == K.EXPENSE:
        return ("expense", t.category or "uncategorized")
    return None


def _label(subject: tuple[str, str]) -> str:
    if subject == SALES:
        return "Sales"
    return subject[1].replace("_", " ").capitalize()


def _median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return Decimal(0)
    mid = n // 2
    return ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _spread(rates: list[Decimal], typical: Decimal) -> Decimal:
    """Robust standard deviation (MAD scaled to match a normal distribution), floored so that
    a perfectly steady history doesn't make every small wobble look extreme."""
    mad = _median([abs(r - typical) for r in rates])
    return max(mad * Decimal("1.4826"), typical * SPREAD_FLOOR)


def _confidence(active_months: int, z: Decimal | None) -> Confidence:
    conf = Confidence(level="high")
    conf.reasons.append(f"Compared with {active_months} months of your own history.")
    if active_months < HIGH_CONFIDENCE_MONTHS:
        conf.lower(
            "medium",
            f"Only {active_months} active months of history. Six or more makes this more certain.",
        )
    if z is not None and abs(z) < HIGH_CONFIDENCE_Z:
        conf.lower("medium", "The change is outside the usual range, but not by a wide margin.")
    return conf


def _flag(
    kind: str,
    subject: tuple[str, str],
    message: str,
    *,
    current: Decimal,
    typical: Decimal,
    pct: Decimal | None,
    z: Decimal | None,
    baseline: _Baseline,
    months_with_activity: int,
) -> dict:
    return {
        "kind": kind,
        "subject": _label(subject),
        "subject_type": "sales" if subject == SALES else "expense_category",
        "message": message,
        "current": Metric(money(current), "known").as_dict(),
        "typical": Metric(money(typical), "calculated").as_dict(),
        "change_pct": str(pct) if pct is not None else None,
        "z_score": str(z.quantize(Decimal("0.1"))) if z is not None else None,
        "basis": "calculated",
        "confidence": _confidence(len(baseline.active), z).as_dict(),
        "evidence": {
            "baseline_start": baseline.start,
            "baseline_end": baseline.end,
            "active_months": len(baseline.active),
            "months_with_activity": months_with_activity,
        },
    }


def anomalies_from(view: LedgerView, start: date, end: date) -> dict:
    months = baseline_months(start)
    base_start, base_end = months[0][0], months[-1][1]
    active_keys = {
        _month_key(t.occurred_on) for t in view.txns if base_start <= t.occurred_on <= base_end
    }
    active = [(s, e) for s, e in months if _month_key(s) in active_keys]
    baseline = _Baseline(base_start, base_end, [_month_key(s) for s, _ in active])

    meta = {
        "period": {"start": start, "end": end},
        "baseline": {
            "start": base_start,
            "end": base_end,
            "months": BASELINE_MONTHS,
            "active_months": len(active),
            "required_months": MIN_HISTORY_MONTHS,
        },
    }
    if len(active) < MIN_HISTORY_MONTHS:
        return {
            **meta,
            "status": "not_enough_history",
            "reason": (
                f"Anomaly checks need at least {MIN_HISTORY_MONTHS} months with recorded activity "
                f"before {start:%B %Y}. This business has {len(active)} in the last "
                f"{BASELINE_MONTHS}."
            ),
            "checked": 0,
            "flags": [],
        }

    # Totals per subject and month for the baseline, and for the period itself.
    monthly: dict[tuple[str, str], dict[tuple[int, int], Decimal]] = defaultdict(
        lambda: defaultdict(Decimal)
    )
    current: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for t in view.txns:
        subject = _subject(t)
        if subject is None:
            continue
        if base_start <= t.occurred_on <= base_end:
            monthly[subject][_month_key(t.occurred_on)] += t.amount_minor
        if start <= t.occurred_on <= end:
            current[subject] += t.amount_minor

    period_days = (end - start).days + 1
    flags: list[dict] = []
    checked = 0
    for subject in set(monthly) | set(current):
        totals = monthly.get(subject, {})
        rates = [
            Decimal(totals.get(key, 0)) / monthrange(key[0], key[1])[1] for key in baseline.active
        ]
        typical_rate = _median(rates)
        cur_total = Decimal(current.get(subject, 0))
        seen = sum(1 for key in baseline.active if totals.get(key, 0))
        is_expense = subject != SALES

        if typical_rate == 0:
            # Never (or rarely) spent on this before. Sales with no history can't be compared.
            if is_expense and cur_total >= MIN_CHANGE_MINOR:
                checked += 1
                flags.append(
                    _flag(
                        "new_expense",
                        subject,
                        f"{_label(subject)} spending of {naira(cur_total)} is new: it appeared "
                        f"in {seen} of your last {len(baseline.active)} active months.",
                        current=cur_total,
                        typical=Decimal(0),
                        pct=None,
                        z=None,
                        baseline=baseline,
                        months_with_activity=seen,
                    )
                )
            continue

        checked += 1
        typical_total = typical_rate * period_days
        cur_rate = cur_total / period_days
        z = (cur_rate - typical_rate) / _spread(rates, typical_rate)
        pct = change(cur_total, typical_total)
        delta = abs(cur_total - typical_total)
        if abs(z) < Z_THRESHOLD or delta < MIN_CHANGE_MINOR or pct is None:
            continue
        if abs(pct) < MIN_CHANGE_PCT:
            continue

        up = z > 0
        if is_expense:
            kind = "expense_spike" if up else "expense_drop"
            verb = "higher" if up else "lower"
            message = (
                f"{_label(subject)} spending is {abs(pct)}% {verb} than usual for this period."
            )
        else:
            kind = "sales_spike" if up else "sales_drop"
            verb = "higher" if up else "lower"
            message = f"Sales are {abs(pct)}% {verb} than usual for a period this length."
        flags.append(
            _flag(
                kind,
                subject,
                message,
                current=cur_total,
                typical=typical_total,
                pct=pct,
                z=z,
                baseline=baseline,
                months_with_activity=seen,
            )
        )

    # Most unusual first: new spending (no score) after scored changes of similar size.
    flags.sort(key=lambda f: -abs(Decimal(f["z_score"])) if f["z_score"] else 0)
    return {**meta, "status": "ok", "reason": None, "checked": checked, "flags": flags}
