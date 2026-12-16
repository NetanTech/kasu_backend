"""Channel, location and time of day on transactions, and the sales-mix breakdown (PRD §10.2)."""

from app.services.normalization import normalize_channel, normalize_location

OCT = {"start": "2026-10-01", "end": "2026-10-31"}


def _sale(api, amount, day="2026-10-05", **extra):
    res = api.post(
        "/transactions",
        json={"kind": "sale", "amount": str(amount), "occurred_on": day, **extra},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _by_key(rows):
    return {row["key"]: row for row in rows}


def test_normalizers():
    assert normalize_channel("Walk-in") == "walk_in"
    assert normalize_channel("  in store ") == "walk_in"
    assert normalize_channel("WA") == "whatsapp"
    assert normalize_channel("Market stall") == "market_stall"
    assert normalize_channel("   ") is None
    assert normalize_channel(None) is None
    assert normalize_location("  Ikeja   GRA ") == "Ikeja GRA"
    assert normalize_location("") is None


def test_channel_location_and_time_are_recorded(api):
    txn = _sale(api, 5000, channel="WhatsApp", location="Ikeja", occurred_time="14:30")
    assert txn["channel"] == "whatsapp"
    assert txn["location"] == "Ikeja"
    assert txn["occurred_time"] == "14:30:00"

    listed = api.get("/transactions").json()["items"][0]
    assert (listed["channel"], listed["location"], listed["occurred_time"]) == (
        "whatsapp",
        "Ikeja",
        "14:30:00",
    )


def test_fields_can_be_corrected_and_cleared_with_history(api):
    txn = _sale(api, 5000, channel="whatsapp", location="Ikeja", occurred_time="14:30")

    fixed = api.patch(
        f"/transactions/{txn['id']}",
        json={"channel": "walk in", "occurred_time": "09:05", "reason": "wrong channel"},
    ).json()
    assert fixed["channel"] == "walk_in"
    assert fixed["occurred_time"] == "09:05:00"

    cleared = api.patch(f"/transactions/{txn['id']}", json={"location": None}).json()
    assert cleared["location"] is None

    # The audit trail records the old and new time, so the time field round-trips to JSON.
    history = api.get(f"/transactions/{txn['id']}/history").json()
    assert [e["event_type"] for e in history] == ["created", "corrected", "corrected"]
    assert history[1]["changes"]["occurred_time"] == ["14:30:00", "09:05:00"]


def test_invalid_time_is_rejected(api):
    res = api.post(
        "/transactions",
        json={
            "kind": "sale",
            "amount": "5000",
            "occurred_on": "2026-10-05",
            "occurred_time": "25:00",
        },
    )
    assert res.status_code == 422


def test_sales_mix_breaks_down_sales_only(api):
    # Oct 5 2026 is a Monday, Oct 6 a Tuesday, Oct 10 a Saturday.
    _sale(api, 10_000, "2026-10-05", channel="walk in", location="Ikeja", occurred_time="09:15")
    _sale(api, 30_000, "2026-10-06", channel="whatsapp", location="ikeja ", occurred_time="09:40")
    _sale(api, 20_000, "2026-10-06", channel="Walk-in", location="Yaba", occurred_time="18:00")
    _sale(api, 40_000, "2026-10-10")  # nothing recorded about how it happened
    # An expense is not a sale, so it stays out of the mix.
    api.post(
        "/transactions",
        json={
            "kind": "expense",
            "amount": "99999",
            "occurred_on": "2026-10-06",
            "channel": "whatsapp",
            "category": "transport",
        },
    )

    mix = api.get("/analytics/sales-mix", params=OCT).json()
    assert mix["total_sales"] == {"value": "100000.00", "basis": "known"}
    assert mix["sales_count"] == 4

    channels = _by_key(mix["by_channel"])
    assert channels["walk_in"]["revenue"]["value"] == "30000.00"
    assert channels["walk_in"]["transactions"] == 2
    assert channels["whatsapp"]["share"] == {"value": "30.0", "basis": "calculated"}
    assert channels[None]["label"] == "Not recorded"
    assert mix["by_channel"][-1]["key"] is None  # unrecorded always last

    locations = _by_key(mix["by_location"])
    assert locations["ikeja"]["revenue"]["value"] == "40000.00"
    assert locations["ikeja"]["label"] == "Ikeja"  # first spelling seen
    assert locations["yaba"]["share"]["value"] == "20.0"
    assert locations[None]["label"] == "Not recorded"

    hours = mix["by_hour"]
    assert [row["label"] for row in hours] == ["09:00", "18:00", "Not recorded"]
    assert hours[0]["revenue"]["value"] == "40000.00"

    days = mix["by_weekday"]
    assert [row["label"] for row in days] == ["Monday", "Tuesday", "Saturday"]
    assert [row["share"]["value"] for row in days] == ["10.0", "50.0", "40.0"]

    # Every breakdown adds up to the total, so the shares sum to 100%.
    for rows in (mix["by_channel"], mix["by_location"], mix["by_hour"], mix["by_weekday"]):
        assert sum(float(r["share"]["value"]) for r in rows) == 100.0


def test_sales_mix_with_no_sales_is_empty(api):
    mix = api.get("/analytics/sales-mix", params=OCT).json()
    assert mix["total_sales"]["value"] == "0.00"
    assert mix["sales_count"] == 0
    assert mix["by_channel"] == mix["by_location"] == mix["by_hour"] == mix["by_weekday"] == []
