"""Product analytics events and the D8 metrics report (PRD §30)."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.tenancy import system_scope
from app.models import AnalyticsEvent
from app.models.enums import AnalyticsEventName
from app.services.product_metrics import TARGETS, report

OCT = {"start": "2026-10-01", "end": "2026-10-31"}


def test_signup_and_recorded_events_fire(api, db):
    # create_business (via api fixture) already wrote signup.
    with system_scope(db):
        events = list(db.scalars(select(AnalyticsEvent)))
    assert any(e.event == AnalyticsEventName.SIGNUP for e in events)

    res = api.post(
        "/transactions",
        json={"kind": "sale", "amount": "1000.00", "occurred_on": "2026-10-10"},
    )
    assert res.status_code == 201, res.text

    with system_scope(db):
        recorded = [
            e for e in db.scalars(select(AnalyticsEvent)) if e.event == AnalyticsEventName.RECORDED
        ]
    assert len(recorded) == 1
    assert recorded[0].properties["transaction_id"] == res.json()["id"]


def test_first_dashboard_once_and_void_does_not_record(api, db):
    txn = api.post(
        "/transactions",
        json={"kind": "sale", "amount": "500.00", "occurred_on": "2026-10-10"},
    ).json()
    assert api.post(f"/transactions/{txn['id']}/void", json={"reason": "dup"}).status_code == 200

    assert api.get("/dashboard", params=OCT).status_code == 200
    assert api.get("/dashboard", params=OCT).status_code == 200  # still once

    with system_scope(db):
        dash = [
            e
            for e in db.scalars(select(AnalyticsEvent))
            if e.event == AnalyticsEventName.FIRST_DASHBOARD
        ]
        recorded = [
            e for e in db.scalars(select(AnalyticsEvent)) if e.event == AnalyticsEventName.RECORDED
        ]
    assert len(dash) == 1
    # void does not emit a second recorded; create already emitted one
    assert len(recorded) == 1


def test_metrics_report_against_pilot_targets(api, db):
    api.post(
        "/transactions",
        json={"kind": "sale", "amount": "1000.00", "occurred_on": "2026-10-10"},
    )
    api.get("/dashboard", params=OCT)
    api.get("/insights", params=OCT)

    with system_scope(db):
        out = report(db, as_of=datetime(2026, 10, 31, tzinfo=UTC))

    assert out["definitions"]["active"].startswith("at least one confirmed")
    assert set(TARGETS) <= set(out["metrics"])
    assert out["counts"]["signups"] >= 1
    assert out["counts"]["activated"] >= 1
    for name, metric in out["metrics"].items():
        assert metric["target"] == TARGETS[name]
        assert metric["pilot"] is True


def test_day_n_retention_uses_bounded_window(api, db):
    """Day N retention = active in days N..N+6, not exactly day N."""
    # Activation today relative to a fixed as_of far enough for day-7 maturity.
    api.post(
        "/transactions",
        json={"kind": "sale", "amount": "100.00", "occurred_on": "2026-01-01"},
    )
    # Record again on day 9 (inside 7..13 window).
    later = api.post(
        "/transactions",
        json={"kind": "sale", "amount": "50.00", "occurred_on": "2026-01-10"},
    )
    assert later.status_code == 201

    with system_scope(db):
        # Shift occurred_at on the second recorded event into the day-7 window after activation.
        rows = list(
            db.scalars(
                select(AnalyticsEvent)
                .where(AnalyticsEvent.event == AnalyticsEventName.RECORDED)
                .order_by(AnalyticsEvent.occurred_at)
            )
        )
        assert len(rows) >= 2
        base = rows[0].occurred_at
        rows[1].occurred_at = base + timedelta(days=9)
        db.commit()
        out = report(db, as_of=base + timedelta(days=40))

    assert out["metrics"]["day_7_retention"]["value"] == 1.0
