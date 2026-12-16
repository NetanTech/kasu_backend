"""Item 19: market prices. Each price keeps its source, location, time and confidence, and stale
prices are flagged (PRD §14)."""

import uuid
from datetime import UTC, datetime, timedelta

from tests.conftest import register
from tests.test_team import join


def _when(days_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()


def _price(api, *, days_ago=1, price="1200", product="Rice", location="Mile 12", **extra):
    body = {
        "product_name": product,
        "price": price,
        "unit": "50kg bag",
        "location": location,
        "source": "Mile 12 traders",
        "source_kind": "market_survey",
        "observed_at": _when(days_ago),
        **extra,
    }
    res = api.post("/market-prices", json=body)
    assert res.status_code == 201, res.text
    return res.json()


def _ids(payload) -> list[str]:
    return [p["id"] for p in payload["prices"]]


def test_a_price_shows_its_source_location_time_and_confidence(api):
    p = _price(api)
    assert p["price"] == "1200.00"
    assert p["unit"] == "50kg bag"
    assert p["location"] == "Mile 12"
    assert p["source"] == "Mile 12 traders"
    assert p["source_kind"] == "market_survey"
    assert p["observed_at"]
    assert p["product_name"] == "Rice"
    assert p["basis"] == "known"
    assert p["confidence"]["level"] == "medium"
    assert p["freshness"] == "fresh"
    assert p["age_days"] == 1


def test_the_source_kind_sets_the_confidence(api):
    published = _price(api, source_kind="published", days_ago=0)
    reported = _price(api, source_kind="reported", days_ago=0)
    assert published["confidence"]["level"] == "high"
    assert reported["confidence"]["level"] == "low"


def test_old_prices_are_flagged_stale_and_lose_confidence(api):
    p = _price(api, source_kind="published", days_ago=30)
    assert p["freshness"] == "stale"
    assert p["age_days"] == 30
    assert p["confidence"]["level"] == "low"
    assert any("stale" in r for r in p["confidence"]["reasons"])

    listed = api.get("/market-prices").json()["prices"][0]
    assert listed["freshness"] == "stale"


def test_latest_is_the_newest_price_per_product_and_location(api):
    _price(api, days_ago=10, source_kind="published", price="1000")
    newest_mile12 = _price(api, days_ago=2, price="1100")
    oja_oba = _price(api, days_ago=1, location="Oja Oba", price="1300")
    beans = _price(api, days_ago=3, product="Beans", price="900")

    latest = api.get("/market-prices/latest").json()["prices"]
    assert len(latest) == 3
    ids = {p["id"] for p in latest}
    assert newest_mile12["id"] in ids
    assert oja_oba["id"] in ids
    assert beans["id"] in ids
    assert "1000.00" not in {p["price"] for p in latest}


def test_location_matching_ignores_case(api):
    _price(api, days_ago=5, location="Mile 12", price="1000")
    newer = _price(api, days_ago=1, location="mile 12", price="1100")

    latest = api.get("/market-prices/latest").json()["prices"]
    assert [p["id"] for p in latest] == [newer["id"]]

    filtered = api.get("/market-prices", params={"location": "MILE 12"}).json()["prices"]
    assert len(filtered) == 2


def test_voiding_removes_a_price_from_the_current_prices(api):
    older = _price(api, days_ago=5, price="1000")
    wrong = _price(api, days_ago=1, price="9999")

    voided = api.post(f"/market-prices/{wrong['id']}/void", json={"reason": "typo"})
    assert voided.status_code == 200, voided.text
    assert voided.json()["void_reason"] == "typo"
    assert voided.json()["voided_at"]

    latest = api.get("/market-prices/latest").json()["prices"]
    assert [p["id"] for p in latest] == [older["id"]]

    assert wrong["id"] not in _ids(api.get("/market-prices").json())
    assert wrong["id"] in _ids(api.get("/market-prices", params={"include_voided": True}).json())

    again = api.post(f"/market-prices/{wrong['id']}/void", json={"reason": "again"})
    assert again.status_code == 409


def test_refusals_are_clear(api):
    def attempt(**changes):
        body = {
            "product_name": "Rice",
            "price": "1200",
            "unit": "kg",
            "location": "Mile 12",
            "source": "Trader",
            "source_kind": "reported",
            "observed_at": _when(0),
            **changes,
        }
        return api.post("/market-prices", json=body)

    assert attempt(price="0").status_code == 422
    assert attempt(price="-5").status_code == 422
    assert attempt(source_kind="rumour").status_code == 422
    assert attempt(product_name=None).status_code == 422  # neither product_id nor name
    assert attempt(product_id=str(uuid.uuid4())).status_code == 422  # both at once

    future = attempt(observed_at=_when(-3))
    assert future.status_code == 422
    assert "future" in future.json()["detail"]

    naive = attempt(observed_at=datetime.now().replace(microsecond=0).isoformat())
    assert naive.status_code == 422
    assert "timezone" in naive.json()["detail"]


def test_unknown_product_id_is_refused(api):
    res = api.post(
        "/market-prices",
        json={
            "product_id": str(uuid.uuid4()),
            "price": "1200",
            "unit": "kg",
            "location": "Mile 12",
            "source": "Trader",
            "source_kind": "reported",
            "observed_at": _when(0),
        },
    )
    assert res.status_code == 422
    assert res.json()["detail"] == "Unknown product_id"


def test_the_responses_never_claim_to_be_live(api):
    _price(api)
    body = api.get("/market-prices").json()
    assert "real-time" not in str(body).lower()
    assert body["disclaimer"].startswith("Each price is as its source observed it")


def test_staff_can_record_viewers_only_read(client, api, business):
    base = f"/v1/businesses/{business}/market-prices"
    viewer, _ = join(client, api, "viewer")
    member, _ = join(client, api, "member")
    body = {
        "product_name": "Rice",
        "price": "1200",
        "unit": "kg",
        "location": "Mile 12",
        "source": "Trader",
        "source_kind": "reported",
        "observed_at": _when(0),
    }

    assert client.post(base, json=body, headers=viewer).status_code == 403
    assert client.post(base, json=body, headers=member).status_code == 201
    assert client.get(base, headers=viewer).status_code == 200


def test_outsiders_see_nothing_and_other_businesses_prices_stay_apart(client, api, business):
    _price(api)
    outsider = register(client, f"outsider-{uuid.uuid4().hex[:6]}@example.com")
    assert (
        client.get(f"/v1/businesses/{business}/market-prices", headers=outsider).status_code == 404
    )

    # A second business records its own price. The first business never sees it.
    other = register(client, f"other-{uuid.uuid4().hex[:6]}@example.com")
    other_id = client.post("/v1/businesses", json={"name": "Other Shop"}, headers=other).json()[
        "id"
    ]
    client.post(
        f"/v1/businesses/{other_id}/market-prices",
        json={
            "product_name": "Rice",
            "price": "7777",
            "unit": "kg",
            "location": "Elsewhere",
            "source": "Other",
            "source_kind": "reported",
            "observed_at": _when(0),
        },
        headers=other,
    )
    prices = api.get("/market-prices").json()["prices"]
    assert {p["price"] for p in prices} == {"1200.00"}


def test_export_includes_market_prices(api):
    _price(api)
    _price(api, product="Beans", price="900")
    export = api.get("/export").json()
    assert export["record_counts"]["market_prices"] == 2
    assert {p["unit"] for p in export["market_prices"]} == {"50kg bag"}
