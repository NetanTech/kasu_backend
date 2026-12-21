"""Item 18: real growth is nominal growth with the change in prices taken out (PRD §13)."""

from datetime import date
from decimal import Decimal

import pytest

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


def _load(db, month: date, index: str, base: str = "2024=100") -> None:
    # NBS publishes a month's index in the middle of the following month.
    next_month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    inflation.load_index(
        db, month, Decimal(index), "NBS test table", base, next_month.replace(day=16)
    )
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
    args = ["--base", "2024=100", "--released", "2026-11-16"]
    assert cpi_job.main(["load", "2026-10", "110.5", "NBS test table", *args]) == 0
    assert cpi_job.main(["load", "2026-10", "111", "NBS test table", *args]) == 1
    assert cpi_job.main(["load", "2026-11", "0", "NBS test table", *args]) == 1
    assert cpi_job.main(["list"]) == 0

    out = capsys.readouterr()
    assert "Loaded 2026-10: 110.5" in out.out
    assert "2026-10  110.5000  base 2024=100  released 2026-11-16  NBS test table" in out.out
    assert "already loaded" in out.err


def test_the_operator_must_say_the_base_and_release_date():
    # argparse exits with status 2 when a required option is missing.
    with pytest.raises(SystemExit) as exc:
        cpi_job.main(["load", "2026-10", "110.5", "NBS test table"])
    assert exc.value.code == 2


def test_a_release_before_the_month_ends_is_refused(db):
    with pytest.raises(inflation.InflationError, match="after Oct 2026 ends"):
        inflation.load_index(
            db, date(2026, 10, 1), Decimal("110"), "NBS test table", "2024=100", date(2026, 10, 31)
        )


def test_a_blank_base_year_is_refused(db):
    with pytest.raises(inflation.InflationError, match="base year"):
        inflation.load_index(
            db, date(2026, 10, 1), Decimal("110"), "NBS test table", "  ", date(2026, 11, 16)
        )


def test_months_on_different_bases_are_never_spliced(api, db):
    _shop_grew_from_80k_to_100k(api)
    _load(db, date(2026, 9, 1), "100", base="2024=100")
    _load(db, date(2026, 10, 1), "110", base="2026=100")

    res = api.get("/analytics/inflation", params=OCT).json()
    assert res["available"] is False
    assert "2024=100" in res["reason"] and "2026=100" in res["reason"]
    assert "real_revenue_growth_pct" not in res  # no figure is produced across the rebase


def test_a_result_says_which_base_and_release_it_used(api, db):
    _shop_grew_from_80k_to_100k(api)
    _load(db, date(2026, 9, 1), "100")
    _load(db, date(2026, 10, 1), "110")

    res = api.get("/analytics/inflation", params=OCT).json()
    assert res["base_year"] == "2024=100"
    assert res["released_on"] == "2026-11-16"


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
