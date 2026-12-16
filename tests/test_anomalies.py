"""Anomaly detection against the business's own history (PRD §10.4, §24)."""

from datetime import date

from app.services.anomalies import baseline_months

OCT = {"start": "2026-10-01", "end": "2026-10-31"}

# Six steady months (Apr-Sep 2026): sales ~₦100k, rent ₦50k, transport ~₦20k.
SALES = [100_000, 104_000, 96_000, 101_000, 99_000, 100_000]


def _post(api, kind, amount, day, **extra):
    res = api.post(
        "/transactions", json={"kind": kind, "amount": str(amount), "occurred_on": day, **extra}
    )
    assert res.status_code == 201, res.text
    return res.json()


def _history(api):
    """Steady sales, rent and transport for the baseline months."""
    for i, amount in enumerate(SALES):
        month = 4 + i
        _post(api, "sale", amount, f"2026-{month:02d}-10")
        _post(api, "expense", 50_000, f"2026-{month:02d}-05", category="rent")
        _post(api, "expense", 20_000, f"2026-{month:02d}-12", category="transport")


def _anomalies(api, **params):
    res = api.get("/analytics/anomalies", params={**OCT, **params})
    assert res.status_code == 200, res.text
    return res.json()


def _by_kind(body):
    return {flag["kind"]: flag for flag in body["flags"]}


def test_baseline_is_the_six_whole_months_before_the_period():
    months = baseline_months(date(2026, 10, 1))
    assert months[0] == (date(2026, 4, 1), date(2026, 4, 30))
    assert months[-1] == (date(2026, 9, 1), date(2026, 9, 30))
    # A partial month at the start of the period isn't part of the baseline.
    assert baseline_months(date(2026, 10, 15)) == months


def test_a_normal_month_raises_no_flags(api):
    _history(api)
    _post(api, "sale", 103_000, "2026-10-10")
    _post(api, "expense", 50_000, "2026-10-05", category="rent")
    _post(api, "expense", 21_000, "2026-10-12", category="transport")

    body = _anomalies(api)
    assert body["status"] == "ok"
    assert body["baseline"]["active_months"] == 6
    assert body["flags"] == []
    assert body["checked"] == 3  # sales, rent and transport were all compared


def test_a_seeded_spike_is_flagged_with_evidence_and_confidence(api):
    _history(api)
    _post(api, "sale", 300_000, "2026-10-10")  # three times the usual month
    _post(api, "expense", 50_000, "2026-10-05", category="rent")
    _post(api, "expense", 90_000, "2026-10-12", category="transport")  # 4.5x the usual

    flags = _by_kind(_anomalies(api))
    assert set(flags) == {"sales_spike", "expense_spike"}  # rent is unchanged

    sales = flags["sales_spike"]
    assert sales["subject"] == "Sales"
    assert sales["subject_type"] == "sales"
    assert float(sales["change_pct"]) > 150
    assert sales["current"] == {"value": "300000.00", "basis": "known"}
    assert sales["basis"] == "calculated"
    assert sales["confidence"]["level"] == "high"
    assert sales["evidence"]["active_months"] == 6
    assert sales["evidence"]["baseline_start"] == "2026-04-01"

    transport = flags["expense_spike"]
    assert transport["subject"] == "Transport"
    assert transport["subject_type"] == "expense_category"
    assert float(transport["change_pct"]) > 300


def test_a_sharp_drop_in_sales_is_flagged(api):
    _history(api)
    _post(api, "sale", 20_000, "2026-10-10")

    flags = _by_kind(_anomalies(api))
    assert set(flags) == {"sales_drop", "expense_drop"}
    assert float(flags["sales_drop"]["change_pct"]) < -50
    assert flags["sales_drop"]["message"].startswith("Sales are ")


def test_spending_never_seen_before_is_flagged_as_new(api):
    _history(api)
    _post(api, "sale", 100_000, "2026-10-10")
    _post(api, "expense", 50_000, "2026-10-05", category="rent")
    _post(api, "expense", 20_000, "2026-10-12", category="transport")
    _post(api, "expense", 80_000, "2026-10-20", category="repairs")

    body = _anomalies(api)
    new = _by_kind(body)["new_expense"]
    assert new["subject"] == "Repairs"
    assert new["change_pct"] is None
    assert new["z_score"] is None
    assert new["evidence"]["months_with_activity"] == 0
    assert "appeared in 0 of your last 6 active months" in new["message"]


def test_too_little_history_gets_no_flags_and_says_why(api):
    # Only two months with any activity in the baseline window.
    _post(api, "sale", 100_000, "2026-08-10")
    _post(api, "sale", 100_000, "2026-09-10")
    _post(api, "sale", 900_000, "2026-10-10")

    body = _anomalies(api)
    assert body["status"] == "not_enough_history"
    assert body["flags"] == []
    assert body["checked"] == 0
    assert body["baseline"]["active_months"] == 2
    assert "at least 3 months" in body["reason"]


def test_voided_transactions_do_not_count(api):
    _history(api)
    _post(api, "sale", 100_000, "2026-10-10")
    _post(api, "expense", 50_000, "2026-10-05", category="rent")
    _post(api, "expense", 20_000, "2026-10-12", category="transport")
    mistake = _post(api, "sale", 900_000, "2026-10-11")
    res = api.post(f"/transactions/{mistake['id']}/void", json={"reason": "typed twice"})
    assert res.status_code == 200, res.text

    assert _anomalies(api)["flags"] == []


def test_flags_are_ordered_most_unusual_first(api):
    _history(api)
    _post(api, "sale", 300_000, "2026-10-10")  # big spike
    _post(api, "expense", 50_000, "2026-10-05", category="rent")
    _post(api, "expense", 20_000, "2026-10-12", category="transport")
    _post(api, "expense", 80_000, "2026-10-20", category="repairs")  # new

    kinds = [flag["kind"] for flag in _anomalies(api)["flags"]]
    assert kinds == ["sales_spike", "new_expense"]
