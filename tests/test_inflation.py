"""Item 18: real growth is nominal growth with the change in prices taken out (PRD §13)."""

from datetime import date
from decimal import Decimal

from app.jobs import cpi as cpi_job
from app.services import inflation

OCT = {"start": "2026-10-01", "end": "2026-10-31"}


def _sale(api, amount: int, day: str) -> None:
    res = api.post(
        "/transactions", json={"kind": "sale", "amount": str(amount), "occurred_on": day}
    )
    assert res.status_code == 201, res.text


def _shop_grew_from_80k_to_100k(api) -> None:
    _sale(api, 80_000, "2026-09-10")
    _sale(api, 100_000, "2026-10-10")


def _load(db, month: date, index: str) -> None:
    inflation.load_index(db, month, Decimal(index), "NBS test table")
    db.commit()


def test_real_growth_takes_the_price_change_out():
    assert inflation.real_growth_pct(Decimal("25.0"), Decimal("10.0")) == Decimal("13.6")
    assert inflation.real_growth_pct(Decimal("5.0"), Decimal("5.0")) == Decimal("0.0")
    assert inflation.real_growth_pct(Decimal("-5.0"), Decimal("10.0")) == Decimal("-13.6")


def test_without_figures_the_result_names_the_missing_months(api):
    _shop_grew_from_80k_to_100k(api)
    res = api.get("/analytics/inflation", params=OCT).json()

    assert res["available"] is False
    assert "Sep 2026" in res["reason"] and "Oct 2026" in res["reason"]
    assert "basis" not in res  # nothing to label when nothing is known


def test_loaded_figures_give_real_growth(api, db):
    _shop_grew_from_80k_to_100k(api)
    _load(db, date(2026, 9, 1), "100")
    _load(db, date(2026, 10, 1), "110")

    res = api.get("/analytics/inflation", params=OCT).json()
    assert res["available"] is True
    assert res["from_month"] == "2026-09" and res["to_month"] == "2026-10"
    assert res["nominal_revenue_growth_pct"] == "25.0"
    assert res["inflation_pct"] == "10.0"
    assert res["real_revenue_growth_pct"] == "13.6"
    assert res["basis"] == "calculated"
    assert res["source"] == "NBS test table"


def test_the_health_score_scores_real_growth_once_figures_are_loaded(api, db):
    _shop_grew_from_80k_to_100k(api)

    skipped = {d["key"]: d for d in api.get("/health-score", params=OCT).json()["dimensions"]}
    assert skipped["inflation_resilience"]["score"] is None
    assert "Sep 2026" in skipped["inflation_resilience"]["explanation"]

    _load(db, date(2026, 9, 1), "100")
    _load(db, date(2026, 10, 1), "110")
    scored = {d["key"]: d for d in api.get("/health-score", params=OCT).json()["dimensions"]}
    # Real growth 13.6% on a scale from -20% (0 points) to +20% (100 points): 84 points.
    assert scored["inflation_resilience"]["score"] == 84
    assert scored["inflation_resilience"]["basis"] == "calculated"


def test_periods_in_one_month_cannot_be_compared(api):
    res = api.get(
        "/analytics/inflation", params={"start": "2026-10-20", "end": "2026-10-25"}
    ).json()
    assert res["available"] is False
    assert "same month" in res["reason"]


def test_each_month_is_loaded_once_by_the_operator(capsys):
    assert cpi_job.main(["load", "2026-10", "110.5", "NBS test table"]) == 0
    assert cpi_job.main(["load", "2026-10", "111", "NBS test table"]) == 1
    assert cpi_job.main(["load", "2026-11", "0", "NBS test table"]) == 1
    assert cpi_job.main(["list"]) == 0

    out = capsys.readouterr()
    assert "Loaded 2026-10: 110.5" in out.out
    assert "2026-10  110.5000  NBS test table" in out.out
    assert "already loaded" in out.err


def test_input_cost_inflation_from_purchases(api):
    """Business-specific input inflation: what this shop paid, not CPI."""
    api.post(
        "/transactions",
        json={
            "kind": "purchase",
            "amount": "200.00",
            "occurred_on": "2026-09-10",
            "product_name": "Rice",
            "quantity": "2",
        },
    )
    api.post(
        "/transactions",
        json={
            "kind": "purchase",
            "amount": "300.00",
            "occurred_on": "2026-10-10",
            "product_name": "Rice",
            "quantity": "2",
        },
    )
    res = api.get("/analytics/inflation", params=OCT).json()
    ic = res["input_costs"]
    assert ic["available"] is True
    assert ic["input_inflation_pct"] == "50.0"
    assert ic["products"][0]["name"] == "Rice"
    assert ic["basis"] == "calculated"


def test_input_cost_inflation_unavailable_without_overlap(api):
    api.post(
        "/transactions",
        json={"kind": "purchase", "amount": "100.00", "occurred_on": "2026-10-10"},
    )
    ic = api.get("/analytics/inflation", params=OCT).json()["input_costs"]
    assert ic["available"] is False
    assert "both" in ic["reason"].lower()
