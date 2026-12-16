"""Forecasts (PRD §24): revenue trend and stock run-out, labelled Forecast, declining when the
history is too thin to support them."""

from datetime import date, timedelta

AS_OF = "2026-12-03"


def _post(api, kind, amount, day, **extra):
    res = api.post(
        "/transactions", json={"kind": kind, "amount": str(amount), "occurred_on": day, **extra}
    )
    assert res.status_code == 201, res.text
    return res.json()


def _forecast(api, **params):
    res = api.get("/analytics/forecast", params={"as_of": AS_OF, **params})
    assert res.status_code == 200, res.text
    return res.json()


def _month(i):
    """The i-th month starting Dec 2025 (0 -> 2025-12, 12 -> 2026-12)."""
    idx = 2025 * 12 + 11 + i
    return idx // 12, idx % 12 + 1


def _sale_in_month(api, i, amount, **extra):
    year, month = _month(i)
    return _post(api, "sale", amount, f"{year}-{month:02d}-10", **extra)


def test_revenue_trend_is_projected_as_a_labelled_range(api):
    # Twelve months (Dec 2025 - Nov 2026) growing by exactly ₦5,000 a month.
    for i in range(12):
        _sale_in_month(api, i, 100_000 + 5_000 * i)

    revenue = _forecast(api)["revenue"]
    assert revenue["status"] == "ok"
    assert revenue["history_months"] == 12
    assert revenue["trend"] == "rising"
    assert [m["month"] for m in revenue["months"]] == ["2027-01", "2027-02", "2027-03"]

    # The line continues exactly: December 2025 was ₦100,000 and each month adds ₦5,000, so
    # January 2027 (13 months later) is ₦165,000 and March 2027 is ₦175,000.
    jan = revenue["months"][0]
    assert jan["expected"] == {"value": "165000.00", "basis": "forecast"}
    assert float(jan["high"]["value"]) - float(jan["low"]["value"]) < 1  # no noise, so no range
    assert revenue["months"][2]["expected"]["value"] == "175000.00"
    assert revenue["confidence"]["level"] == "high"
    assert any("seasons" in r for r in revenue["confidence"]["reasons"])  # limits are stated


def test_revenue_is_declined_with_too_few_months_and_says_why(api):
    for i in (8, 9, 10, 11):  # only four months with any activity
        _sale_in_month(api, i, 100_000)

    revenue = _forecast(api)["revenue"]
    assert revenue["status"] == "not_enough_history"
    assert revenue["months"] == []
    assert revenue["history_months"] == 4
    assert "at least 6 months" in revenue["reason"]


def test_erratic_revenue_is_declined_rather_than_given_a_useless_range(api):
    # Alternating ₦10,000 and ₦500,000 months: any trend line is far too loose to rely on.
    for i in range(12):
        _sale_in_month(api, i, 10_000 if i % 2 == 0 else 500_000)

    revenue = _forecast(api)["revenue"]
    assert revenue["status"] == "declined"
    assert revenue["months"] == []
    assert "swung too much" in revenue["reason"]


def test_stock_run_out_is_projected_from_recent_weekly_sales(api):
    # 100 bags in, then 10 sold in each of the last eight weeks: 20 left at 10 a week.
    _post(api, "purchase", 100_000, "2026-10-01", product_name="Rice", quantity="100")
    as_of = date(2026, 12, 3)
    for week in range(8):
        day = (as_of - timedelta(days=7 * week + 3)).isoformat()  # mid-week, one per week
        _post(api, "sale", 15_000, day, product_name="Rice", quantity="10")

    stock = _forecast(api)["stock"]
    assert stock["status"] == "ok"
    [rice] = stock["items"]
    assert rice["name"] == "Rice"
    assert rice["estimated_on_hand"] == "20.00"
    assert rice["daily_sales"]["expected"] == "1.43"
    assert rice["days_left"]["expected"] == 14
    # Steady weekly sales give a tight range: the run-out date is the same at every pace.
    assert rice["run_out"] == {
        "earliest": "2026-12-17",
        "expected": "2026-12-17",
        "latest": "2026-12-17",
    }
    assert rice["basis"] == "forecast"
    assert rice["stock_basis"] == "estimated"
    assert rice["confidence"]["level"] == "medium"


def test_products_that_cannot_be_projected_are_listed_with_reasons(api):
    # Beans: sold but never bought, so its stock is unknown.
    _post(api, "sale", 5_000, "2026-11-30", product_name="Beans", quantity="5")
    # Garri: stocked, but sold in only two of the last eight weeks.
    _post(api, "purchase", 50_000, "2026-10-01", product_name="Garri", quantity="50")
    _post(api, "sale", 1_000, "2026-11-30", product_name="Garri", quantity="1")
    _post(api, "sale", 1_000, "2026-11-23", product_name="Garri", quantity="1")

    stock = _forecast(api)["stock"]
    assert stock["status"] == "not_enough_history"
    assert stock["items"] == []
    reasons = {d["name"]: d["reason"] for d in stock["declined"]}
    assert "no purchases or count" in reasons["Beans"]
    assert "Sold in only 2 of the last 8 weeks" in reasons["Garri"]


def test_horizon_is_bounded(api):
    res = api.get("/analytics/forecast", params={"as_of": AS_OF, "horizon_months": 12})
    assert res.status_code == 422
