"""Settings categories and alert thresholds persist and change the warnings they control."""


def test_categories_include_defaults_and_custom_names(api):
    listed = api.get("/expense-categories").json()
    names = {(row["group"], row["name"]) for row in listed}
    assert ("business", "Transport") in names
    assert ("personal", "School fees") in names

    created = api.post("/expense-categories", json={"name": "Loading", "group": "business"})
    assert created.status_code == 201, created.text
    assert created.json()["slug"] == "loading"
    assert created.json()["built_in"] is False

    again = api.post("/expense-categories", json={"name": "loading", "group": "business"})
    assert again.status_code == 409

    listed = api.get("/expense-categories").json()
    assert any(row["name"] == "Loading" and row["in_use"] is False for row in listed)


def test_a_category_in_use_cannot_be_removed(api, client):
    created = api.post("/expense-categories", json={"name": "Loading", "group": "business"}).json()
    posted = api.post(
        "/transactions",
        json={
            "kind": "expense",
            "amount": "2000",
            "occurred_on": "2026-12-01",
            "category": "Loading",
        },
    )
    assert posted.status_code == 201, posted.text

    listed = api.get("/expense-categories").json()
    loading = next(row for row in listed if row["slug"] == "loading")
    assert loading["in_use"] is True

    blocked = client.delete(
        f"{api.base}/expense-categories/{created['id']}", headers=api.headers
    )
    assert blocked.status_code == 409

    unused = api.post("/expense-categories", json={"name": "Tips", "group": "personal"}).json()
    removed = client.delete(
        f"{api.base}/expense-categories/{unused['id']}", headers=api.headers
    )
    assert removed.status_code == 204
    listed = api.get("/expense-categories").json()
    assert all(row["slug"] != "tips" for row in listed)


def test_alert_settings_change_the_low_stock_warning(api):
    defaults = api.get("/alert-settings").json()
    assert defaults == {
        "low_stock_days": 16,
        "spending_increase_pct": 25,
        "personal_use_pct": 80,
    }

    api.post(
        "/transactions",
        json={
            "kind": "purchase",
            "amount": "40000",
            "occurred_on": "2026-10-20",
            "product_name": "Beans",
            "quantity": "40",
        },
    )
    for day in range(22, 32):
        api.post(
            "/transactions",
            json={
                "kind": "sale",
                "amount": "2000",
                "occurred_on": f"2026-10-{day}",
                "product_name": "Beans",
                "quantity": "2",
            },
        )
    before = api.get("/analytics/inventory", params={"as_of": "2026-10-31"}).json()
    beans = next(row for row in before["products"] if row["name"] == "Beans")
    assert beans["status"] == "low"

    saved = api.put(
        "/alert-settings",
        json={"low_stock_days": 3, "spending_increase_pct": 40, "personal_use_pct": 90},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["low_stock_days"] == 3

    after = api.get("/analytics/inventory", params={"as_of": "2026-10-31"}).json()
    beans = next(row for row in after["products"] if row["name"] == "Beans")
    assert beans["status"] != "low"
