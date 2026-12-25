"""Answer business questions from computed ledger figures.

The arithmetic stays in the analytics and intelligence services. This module only
matches a question to those figures and writes the reply. A model is not called,
and no merchant data leaves the server.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any

from app.services.intelligence import Snapshot, insights_from

Intent = str

_UNSUPPORTED = (
    "I can answer questions about sales, profit, expenses, cash, stock, customers, "
    "and personal use from the records in this business."
)

# More specific intents are checked first so "profit went to personal use" does not
# fall through to a general profit answer.
_INTENT_PATTERNS: tuple[tuple[Intent, tuple[str, ...]], ...] = (
    ("personal_use", ("personal use", "personal spending", "withdraw", "took out", "taken out")),
    ("customers", ("customer", "inactive", "dormant", "stopped buying")),
    ("expenses", ("expense", "expenses", "spending")),
    ("stock", ("stock", "inventory", "running out", "reorder")),
    ("hire", ("hire", "afford", "worker", "staff", "employee")),
    ("cash", ("cash", "runway")),
    ("profit", ("profit", "loss", "margin")),
    ("sales", ("sales", "revenue", "sold", "selling")),
    ("performance", ("perform", "how did", "business", "doing")),
)


def classify(question: str) -> Intent:
    text = re.sub(r"[^a-z0-9\s]", " ", question.lower())
    text = re.sub(r"\s+", " ", text).strip()
    for intent, phrases in _INTENT_PATTERNS:
        if any(phrase in text for phrase in phrases):
            return intent
    return "unsupported"


def _naira(value: Any) -> str:
    amount = Decimal(str(value or 0))
    sign = "-" if amount < 0 else ""
    amount = abs(amount)
    if amount == amount.to_integral():
        return f"{sign}₦{amount:,.0f}"
    return f"{sign}₦{amount:,.2f}"


def _pct(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return f"{Decimal(str(value)):.1f}%"


def _reply(
    *,
    question: str,
    start: date,
    end: date,
    status: str,
    intent: Intent,
    what_happened: str,
    sources: list[str],
    why: str | None = None,
    evidence: dict[str, Any] | None = None,
    confidence: str | None = None,
    what_to_do: str | None = None,
) -> dict[str, Any]:
    return {
        "question": question,
        "period": {"start": start, "end": end},
        "status": status,
        "intent": intent,
        "what_happened": what_happened,
        "why": why,
        "evidence": evidence or {},
        "confidence": confidence,
        "what_to_do": what_to_do,
        "sources": sources,
    }


def _missing(
    question: str, start: date, end: date, intent: Intent, message: str, sources: list[str]
):
    return _reply(
        question=question,
        start=start,
        end=end,
        status="not_enough_data",
        intent=intent,
        what_happened=message,
        sources=sources,
        what_to_do="Record the missing sales, expenses, or other entries, then ask again.",
    )


def _related_insight(snap: Snapshot, codes: set[str]):
    for insight in insights_from(snap):
        if insight.code in codes:
            return insight
    return None


def answer_question(question: str, snap: Snapshot) -> dict[str, Any]:
    intent = classify(question)
    start, end = snap.start, snap.end
    overview = snap.overview
    confidence = overview["confidence"]["level"]
    transactions = overview["data"]["transactions"]

    if intent == "unsupported":
        return _missing(question, start, end, intent, _UNSUPPORTED, [])

    if intent == "hire":
        sources = ["overview.net_profit", "overview.cash_balance"]
        if transactions == 0:
            return _missing(
                question,
                start,
                end,
                intent,
                "There are no records in this period, so a hire cannot be judged yet.",
                sources,
            )
        profit = overview["net_profit"]["value"]
        cash = overview["cash_balance"]["value"]
        return _reply(
            question=question,
            start=start,
            end=end,
            status="not_enough_data",
            intent=intent,
            what_happened=(
                "I cannot say whether you can afford another worker, because the wage is not "
                f"in the records. In this period the business made {_naira(profit)} profit, "
                f"and cash is {_naira(cash)}."
            ),
            why="A hire decision needs the extra wage. The ledger only shows profit and cash.",
            evidence={"net_profit": profit, "cash_balance": cash},
            confidence=confidence,
            what_to_do="Ask about profit or cash, or record the planned wage as an expense first.",
            sources=sources,
        )

    if transactions == 0 and intent != "customers":
        return _missing(
            question,
            start,
            end,
            intent,
            "There are no records in this period, so there is not enough data to answer.",
            ["overview.data.transactions"],
        )

    if intent == "performance":
        return _performance(question, snap, confidence)
    if intent == "sales":
        return _sales(question, snap, confidence)
    if intent == "profit":
        return _profit(question, snap, confidence)
    if intent == "expenses":
        return _expenses(question, snap, confidence)
    if intent == "personal_use":
        return _personal_use(question, snap, confidence)
    if intent == "cash":
        return _cash(question, snap, confidence)
    if intent == "stock":
        return _stock(question, snap, confidence)
    return _customers(question, snap, confidence)


def _performance(question: str, snap: Snapshot, confidence: str) -> dict[str, Any]:
    o = snap.overview
    change = _pct(o["change_vs_previous_pct"]["revenue"])
    happened = (
        f"Sales were {_naira(o['revenue']['value'])}, operating expenses were "
        f"{_naira(o['operating_expenses']['value'])}, and profit was "
        f"{_naira(o['net_profit']['value'])}."
    )
    if change:
        happened += f" Sales changed {change} from the previous period."
    insight = _related_insight(
        snap,
        {"revenue_down", "revenue_up", "net_loss", "cash_squeeze", "expenses_outpacing_revenue"},
    )
    return _reply(
        question=question,
        start=snap.start,
        end=snap.end,
        status="answered",
        intent="performance",
        what_happened=happened,
        why=insight.why if insight else None,
        evidence={
            "revenue": o["revenue"]["value"],
            "operating_expenses": o["operating_expenses"]["value"],
            "net_profit": o["net_profit"]["value"],
            "revenue_change_pct": o["change_vs_previous_pct"]["revenue"],
        },
        confidence=confidence,
        what_to_do=insight.recommendation
        if insight
        else "Compare this period with the last one before changing prices or spending.",
        sources=[
            "overview.revenue",
            "overview.operating_expenses",
            "overview.net_profit",
            "overview.change_vs_previous_pct.revenue",
        ],
    )


def _sales(question: str, snap: Snapshot, confidence: str) -> dict[str, Any]:
    o = snap.overview
    if Decimal(o["revenue"]["value"]) == 0:
        return _missing(
            question,
            snap.start,
            snap.end,
            "sales",
            "No sales were recorded in this period, so there is not enough data to answer.",
            ["overview.revenue"],
        )
    change = _pct(o["change_vs_previous_pct"]["revenue"])
    top = snap.products["products"][0] if snap.products["products"] else None
    happened = f"Sales were {_naira(o['revenue']['value'])}."
    if change:
        happened += f" That is a {change} change from the previous period."
    if top:
        happened += f" {top['name']} brought in the most, {_naira(top['revenue'])}."
    insight = _related_insight(snap, {"revenue_down", "revenue_up"})
    sources = ["overview.revenue", "overview.change_vs_previous_pct.revenue"]
    if top:
        sources.append("products.revenue")
    return _reply(
        question=question,
        start=snap.start,
        end=snap.end,
        status="answered",
        intent="sales",
        what_happened=happened,
        why=insight.why if insight else None,
        evidence={
            "revenue": o["revenue"]["value"],
            "revenue_change_pct": o["change_vs_previous_pct"]["revenue"],
            "top_product": top["name"] if top else None,
            "top_product_revenue": top["revenue"] if top else None,
        },
        confidence=confidence,
        what_to_do=insight.recommendation if insight else None,
        sources=sources,
    )


def _profit(question: str, snap: Snapshot, confidence: str) -> dict[str, Any]:
    o = snap.overview
    margin = _pct(o["gross_margin_pct"])
    happened = f"Profit was {_naira(o['net_profit']['value'])}."
    if margin:
        happened += f" Gross margin was {margin}."
    change = _pct(o["change_vs_previous_pct"]["net_profit"])
    if change:
        happened += f" Profit changed {change} from the previous period."
    insight = _related_insight(snap, {"net_loss", "margin_down", "profit_is_estimated"})
    return _reply(
        question=question,
        start=snap.start,
        end=snap.end,
        status="answered",
        intent="profit",
        what_happened=happened,
        why=insight.why if insight else None,
        evidence={
            "net_profit": o["net_profit"]["value"],
            "gross_margin_pct": o["gross_margin_pct"],
            "net_profit_change_pct": o["change_vs_previous_pct"]["net_profit"],
            "basis": o["net_profit"]["basis"],
        },
        confidence=confidence,
        what_to_do=insight.recommendation if insight else None,
        sources=[
            "overview.net_profit",
            "overview.gross_margin_pct",
            "overview.change_vs_previous_pct.net_profit",
        ],
    )


def _expenses(question: str, snap: Snapshot, confidence: str) -> dict[str, Any]:
    categories = snap.expenses["categories"]
    if not categories:
        return _missing(
            question,
            snap.start,
            snap.end,
            "expenses",
            "No business expenses were recorded in this period, so there is not enough data.",
            ["expenses.categories"],
        )

    def change_value(row: dict) -> Decimal:
        raw = row["change_pct"]
        return Decimal(str(raw)) if raw is not None else Decimal("-Infinity")

    risen = [
        row
        for row in categories
        if row["change_pct"] is not None and Decimal(str(row["change_pct"])) > 0
    ]
    focus = max(risen, key=change_value) if risen else categories[0]
    label = focus["category"].replace("_", " ")
    if risen:
        happened = (
            f"{label.capitalize()} increased the most. You spent {_naira(focus['amount'])}, "
            f"up from {_naira(focus['previous_amount'])}."
        )
        why = f"That category rose {focus['change_pct']}% from the previous period."
    else:
        happened = (
            f"No expense category rose from the previous period. The largest spend was "
            f"{label}, at {_naira(focus['amount'])}."
        )
        why = None
    return _reply(
        question=question,
        start=snap.start,
        end=snap.end,
        status="answered",
        intent="expenses",
        what_happened=happened,
        why=why,
        evidence={
            "category": focus["category"],
            "amount": focus["amount"],
            "previous_amount": focus["previous_amount"],
            "change_pct": focus["change_pct"],
            "total": snap.expenses["total"],
        },
        confidence=confidence,
        what_to_do=f"Check the {label} entries for this period before cutting other costs.",
        sources=["expenses.categories", "expenses.total"],
    )


def _personal_use(question: str, snap: Snapshot, confidence: str) -> dict[str, Any]:
    o = snap.overview
    personal = Decimal(o["personal_expenses"]["value"])
    withdrawn = Decimal(o["owner_withdrawals"]["value"])
    taken = personal + withdrawn
    profit = Decimal(o["net_profit"]["value"])
    if profit > 0:
        share = (taken / profit * Decimal(100)).quantize(Decimal("0.1"))
        happened = (
            f"{_naira(taken)} went to personal use. That is {share}% of the "
            f"{_naira(profit)} profit."
        )
    else:
        happened = (
            f"{_naira(taken)} went to personal use. Profit was {_naira(profit)}, "
            "so there is no profit share to compare."
        )
    insight = _related_insight(snap, {"withdrawals_exceed_profit", "high_withdrawals"})
    return _reply(
        question=question,
        start=snap.start,
        end=snap.end,
        status="answered",
        intent="personal_use",
        what_happened=happened,
        why=insight.why
        if insight
        else "Personal expenses and owner withdrawals are the money taken out of the business.",
        evidence={
            "personal_expenses": o["personal_expenses"]["value"],
            "owner_withdrawals": o["owner_withdrawals"]["value"],
            "taken_out": str(taken),
            "net_profit": o["net_profit"]["value"],
        },
        confidence=confidence,
        what_to_do=insight.recommendation
        if insight
        else "Keep personal spending visible so it does not quietly reduce business cash.",
        sources=["overview.personal_expenses", "overview.owner_withdrawals", "overview.net_profit"],
    )


def _cash(question: str, snap: Snapshot, confidence: str) -> dict[str, Any]:
    o = snap.overview
    insight = _related_insight(snap, {"cash_squeeze"})
    return _reply(
        question=question,
        start=snap.start,
        end=snap.end,
        status="answered",
        intent="cash",
        what_happened=(
            f"Cash is {_naira(o['cash_balance']['value'])}. Net cash flow for this period "
            f"was {_naira(o['net_cash_flow']['value'])}."
        ),
        why=insight.why if insight else None,
        evidence={
            "cash_balance": o["cash_balance"]["value"],
            "net_cash_flow": o["net_cash_flow"]["value"],
        },
        confidence=confidence,
        what_to_do=insight.recommendation if insight else None,
        sources=["overview.cash_balance", "overview.net_cash_flow"],
    )


def _stock(question: str, snap: Snapshot, confidence: str) -> dict[str, Any]:
    products = snap.inventory["products"]
    if not products:
        return _missing(
            question,
            snap.start,
            snap.end,
            "stock",
            "No stock is being tracked yet, so there is not enough data to answer.",
            ["inventory.products"],
        )
    low = [p for p in products if p["status"] == "low"]
    dead = [p for p in products if p["status"] == "dead"]
    if low:
        names = ", ".join(p["name"] for p in low[:3])
        happened = f"{names} {'is' if len(low) == 1 else 'are'} running low."
    elif dead:
        names = ", ".join(p["name"] for p in dead[:3])
        verb = "has" if len(dead) == 1 else "have"
        happened = (
            f"No product is below the low-stock warning. {names} {verb} not sold recently."
        )
    else:
        happened = "No tracked product is below the low-stock warning."
    insight = _related_insight(snap, {"low_stock", "dead_stock"})
    return _reply(
        question=question,
        start=snap.start,
        end=snap.end,
        status="answered",
        intent="stock",
        what_happened=happened,
        why=insight.why
        if insight
        else "Stock levels are estimated from purchases, sales, and any stock counts.",
        evidence={
            "low_stock": [p["name"] for p in low],
            "dead_stock": [p["name"] for p in dead],
            "products_tracked": snap.inventory["summary"]["products_tracked"],
        },
        confidence=snap.inventory["confidence"]["level"],
        what_to_do=insight.recommendation
        if insight
        else "Count fast-moving products if the estimate looks wrong.",
        sources=["inventory.products", "inventory.summary"],
    )


def _customers(question: str, snap: Snapshot, confidence: str) -> dict[str, Any]:
    summary = snap.customers["summary"]
    dormant = snap.customers["dormant_customers"]
    if summary["active_customers"] == 0 and not dormant:
        return _missing(
            question,
            snap.start,
            snap.end,
            "customers",
            "Sales in this period have no customer names, so inactive customers cannot be named.",
            ["customers.summary", "customers.dormant_customers"],
        )
    if dormant:
        names = ", ".join(row["name"] for row in dormant[:3])
        verb = "has" if len(dormant) == 1 else "have"
        happened = f"{names} {verb} gone quiet compared with their usual buying pattern."
    else:
        happened = "No regular customer has gone quiet compared with their usual buying pattern."
    insight = _related_insight(snap, {"dormant_customers", "customer_concentration"})
    return _reply(
        question=question,
        start=snap.start,
        end=snap.end,
        status="answered",
        intent="customers",
        what_happened=happened,
        why=insight.why
        if insight
        else (
            "A customer is treated as inactive after a silence longer than twice "
            "their usual gap, and at least 45 days."
        ),
        evidence={
            "dormant_customers": [
                {"name": row["name"], "days_since_last_purchase": row["days_since_last_purchase"]}
                for row in dormant[:5]
            ],
            "active_customers": summary["active_customers"],
        },
        confidence=snap.customers["confidence"]["level"],
        what_to_do=insight.recommendation
        if insight
        else "Record customer names on sales so this check stays useful.",
        sources=["customers.dormant_customers", "customers.summary"],
    )
