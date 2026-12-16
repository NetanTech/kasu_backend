"""Item 21: plans and limits are enforced in the API, and a trial can start and end (PRD §29)."""

import uuid
from datetime import UTC, datetime, timedelta

from app.api.routes import billing as billing_route
from app.jobs import set_plan as set_plan_job
from app.models.enums import Plan
from app.services import billing

START = datetime(2026, 12, 3, 12, tzinfo=UTC)
CSV = b"""Date,Item,Qty,Amount,Type,Customer
01/10/2026,Rice,2,200000,sale,Mrs Bello
03/10/2026,Rice,1,100000,sale,Mrs Bello
04/10/2026,Shop rent,,50000,expense,
"""


def _business(client, auth) -> str:
    """A new business on Free (the `business` fixture starts on Business instead)."""
    res = client.post("/v1/businesses", json={"name": "Corner Shop"}, headers=auth)
    assert res.status_code == 201, res.text
    return f"/v1/businesses/{res.json()['id']}"


def _set_plan(db, base: str, plan: Plan) -> None:
    billing.set_plan(db, uuid.UUID(base.rsplit("/", 1)[-1]), plan)
    db.commit()


def _freeze(monkeypatch, when: datetime) -> None:
    monkeypatch.setattr(billing, "utc_now", lambda: when)
    monkeypatch.setattr(billing_route, "utc_now", lambda: when)


def _sale(client, auth, base: str, **extra):
    body = {"kind": "sale", "occurred_on": "2026-10-05", "amount": "25000", **extra}
    return client.post(f"{base}/transactions", json=body, headers=auth)


def test_a_new_business_starts_on_free(client, auth):
    base = _business(client, auth)
    body = client.get(f"{base}/plan", headers=auth).json()
    assert body["plan"] == "free"
    assert body["effective_plan"] == "free"
    assert body["trial_available"] is True
    assert body["limits"]["team_members"] == 2
    assert body["limits"]["forecasts"] is False
    assert body["usage"] == {"transactions_this_month": 0, "team_members": 1}


def test_the_free_plan_has_two_team_seats(client, auth):
    base = _business(client, auth)
    first = client.post(
        f"{base}/invitations", json={"email": "one@example.com", "role": "member"}, headers=auth
    )
    assert first.status_code == 201, first.text

    second = client.post(
        f"{base}/invitations", json={"email": "two@example.com", "role": "member"}, headers=auth
    )
    assert second.status_code == 402
    detail = second.json()["detail"]
    assert detail["plan"] == "free"
    assert detail["limit"] == 2
    assert detail["used"] == 2


def test_the_monthly_limit_counts_new_entries_and_not_replays_or_voids(client, auth, monkeypatch):
    monkeypatch.setitem(billing.PLAN_LIMITS, Plan.FREE, billing.Limits(2, 2, False, False))
    base = _business(client, auth)

    first = _sale(client, auth, base, client_ref="phone-1:a")
    assert first.status_code == 201, first.text
    replay = _sale(client, auth, base, client_ref="phone-1:a")
    assert replay.status_code == 200  # the same offline entry again: not a new record
    assert _sale(client, auth, base).status_code == 201

    refused = _sale(client, auth, base)
    assert refused.status_code == 402
    detail = refused.json()["detail"]
    assert (detail["plan"], detail["limit"], detail["used"]) == ("free", 2, 2)

    voided = client.post(
        f"{base}/transactions/{first.json()['id']}/void",
        json={"reason": "entered twice"},
        headers=auth,
    )
    assert voided.status_code == 200
    assert _sale(client, auth, base).status_code == 201  # the voided entry freed a slot


def test_the_monthly_limit_resets_when_the_month_does(client, auth, monkeypatch):
    monkeypatch.setitem(billing.PLAN_LIMITS, Plan.FREE, billing.Limits(1, 2, False, False))
    base = _business(client, auth)
    assert _sale(client, auth, base).status_code == 201
    assert _sale(client, auth, base).status_code == 402

    _freeze(monkeypatch, datetime.now(UTC) + timedelta(days=40))  # always a later month
    assert _sale(client, auth, base).status_code == 201


def test_forecasts_and_anomalies_need_the_right_plan(client, auth, db):
    base = _business(client, auth)
    assert client.get(f"{base}/analytics/forecast", headers=auth).status_code == 402
    assert client.get(f"{base}/analytics/anomalies", headers=auth).status_code == 402

    _set_plan(db, base, Plan.STARTER)  # anomalies yes, forecasts no
    assert client.get(f"{base}/analytics/forecast", headers=auth).status_code == 402
    assert client.get(f"{base}/analytics/anomalies", headers=auth).status_code == 200

    _set_plan(db, base, Plan.GROWTH)  # both
    assert client.get(f"{base}/analytics/forecast", headers=auth).status_code == 200
    assert client.get(f"{base}/analytics/anomalies", headers=auth).status_code == 200


def test_a_trial_gives_growth_for_14_days_and_then_ends(client, auth, monkeypatch):
    base = _business(client, auth)
    _freeze(monkeypatch, START)

    started = client.post(f"{base}/plan/trial", headers=auth)
    assert started.status_code == 201, started.text
    body = started.json()
    assert body["plan"] == "free"  # the stored plan does not change
    assert body["effective_plan"] == "growth"
    assert body["trial"]["active"] is True
    assert body["trial"]["days_left"] == 14
    assert body["limits"]["forecasts"] is True
    assert body["trial_available"] is False
    assert client.get(f"{base}/analytics/forecast", headers=auth).status_code == 200

    # Day 15: the trial is over and the business is back on Free.
    _freeze(monkeypatch, START + timedelta(days=15))
    after = client.get(f"{base}/plan", headers=auth).json()
    assert after["effective_plan"] == "free"
    assert after["trial"]["active"] is False
    assert after["trial"]["days_left"] == 0
    assert client.get(f"{base}/analytics/forecast", headers=auth).status_code == 402


def test_a_trial_is_once_per_business(client, auth, monkeypatch):
    base = _business(client, auth)
    _freeze(monkeypatch, START)
    assert client.post(f"{base}/plan/trial", headers=auth).status_code == 201

    again = client.post(f"{base}/plan/trial", headers=auth)
    assert again.status_code == 409
    assert "already used" in again.json()["detail"]

    _freeze(monkeypatch, START + timedelta(days=15))
    assert client.post(f"{base}/plan/trial", headers=auth).status_code == 409


def test_a_paid_plan_cannot_start_a_trial(client, auth, db):
    base = _business(client, auth)
    _set_plan(db, base, Plan.STARTER)
    res = client.post(f"{base}/plan/trial", headers=auth)
    assert res.status_code == 409
    assert "paid plan" in res.json()["detail"]


def test_the_operator_command_sets_a_plan(client, auth):
    base = _business(client, auth)
    business_id = base.rsplit("/", 1)[-1]

    assert set_plan_job.main([business_id, "growth"]) == 0
    assert client.get(f"{base}/plan", headers=auth).json()["plan"] == "growth"
    assert set_plan_job.main([str(uuid.uuid4()), "growth"]) == 1


def test_a_refused_import_writes_nothing(client, auth, monkeypatch):
    monkeypatch.setitem(billing.PLAN_LIMITS, Plan.FREE, billing.Limits(2, 2, False, False))
    base = _business(client, auth)
    batch = client.post(
        f"{base}/imports", files={"file": ("statement.csv", CSV)}, headers=auth
    ).json()

    commit = client.post(f"{base}/imports/{batch['id']}/commit", headers=auth)
    assert commit.status_code == 402
    assert client.get(f"{base}/transactions", headers=auth).json()["total"] == 0
