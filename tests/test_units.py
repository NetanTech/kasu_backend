"""Canonical units and pack sizes (PRD §9): one product per item, quantities in one base unit."""

from decimal import Decimal

from app.services.units import ProductPhrase, canonical_unit, split_product_phrase

OCT = {"start": "2026-10-01", "end": "2026-10-31"}


def _txn(api, kind, amount, day="2026-10-02", **extra):
    res = api.post(
        "/transactions", json={"kind": kind, "amount": str(amount), "occurred_on": day, **extra}
    )
    assert res.status_code == 201, res.text
    return res.json()


def _define(api, product_id, unit, size, size_unit):
    return api.post(
        f"/products/{product_id}/units",
        json={"unit": unit, "size": str(size), "size_unit": size_unit},
    )


def test_phrases_are_split_into_product_and_quantity():
    assert split_product_phrase("50kg rice") == ProductPhrase("rice", Decimal(50), "kg")
    assert split_product_phrase("One bag of rice") == ProductPhrase("rice", Decimal(1), "bag")
    assert split_product_phrase("Rice 2 bags") == ProductPhrase("Rice", Decimal(2), "bag")
    assert split_product_phrase("  Rice   50 KGS ") == ProductPhrase("Rice", Decimal(50), "kg")
    # Only known unit words count, so these names are left whole.
    assert split_product_phrase("Golden Penny Semovita") == ProductPhrase(
        "Golden Penny Semovita", None, None
    )
    assert split_product_phrase("2 in 1 soap") == ProductPhrase("2 in 1 soap", None, None)
    # A zero quantity says nothing useful, but its unit still does.
    assert split_product_phrase("0kg rice") == ProductPhrase("rice", None, "kg")


def test_unit_spellings_are_canonical():
    assert canonical_unit("Bags") == "bag"
    assert canonical_unit(" KGS ") == "kg"
    assert canonical_unit("Litres") == "l"
    assert canonical_unit("   ") is None
    assert canonical_unit(None) is None


def test_equivalent_names_resolve_to_one_product(api):
    first = _txn(api, "purchase", 200_000, product_name="50kg rice")
    product_id = first["product_id"]
    assert first["quantity"] == "50.0000"

    for name in ("Rice", "  RICE ", "rice 2kg"):
        txn = _txn(api, "sale", 1_000, product_name=name, quantity="1")
        assert txn["product_id"] == product_id, name

    assert len(api.get("/products").json()) == 1
    res = api.post(f"/products/{product_id}/aliases", json={"alias": "Rice 50kg"})
    assert res.status_code == 201, res.text
    assert res.json() == ["rice"]


def test_first_unit_becomes_canonical_and_packs_need_a_size(api):
    first = _txn(api, "purchase", 200_000, product_name="50kg rice")
    assert (first["quantity"], first["unit"]) == ("50.0000", "kg")
    product_id = first["product_id"]

    # "one bag" needs to know how many kg are in a bag. Refuse rather than guess.
    res = api.post(
        "/transactions",
        json={
            "kind": "sale",
            "amount": "250000",
            "occurred_on": "2026-10-03",
            "product_id": product_id,
            "quantity": "1",
            "unit": "bag",
        },
    )
    assert res.status_code == 409, res.text
    detail = res.json()["detail"]
    assert detail["message"] == "How many kg are in one bag?"
    assert detail["hint"].endswith(f"/products/{product_id}/units")


def test_pack_size_converts_later_entries_to_the_base_unit(api):
    # Rice is stored in kg. A 50 kg purchase costs 200,000, so each kg costs 4,000.
    first = _txn(api, "purchase", 200_000, product_name="50kg rice")
    product_id = first["product_id"]

    res = _define(api, product_id, "bag", 50, "kg")
    assert res.status_code == 201, res.text
    assert res.json() == {
        "base_unit": "kg",
        "units": [{"unit": "bag", "base_quantity": "50.000000"}],
    }

    sale = _txn(api, "sale", 250_000, "2026-10-03", product_name="one bag rice")
    assert (sale["quantity"], sale["unit"]) == ("50.0000", "kg")
    assert (sale["entered_quantity"], sale["entered_unit"]) == ("1.0000", "bag")

    # 50 kg sold at 4,000 per kg: cost of goods 200,000 and gross profit 50,000.
    overview = api.get("/analytics/overview", params=OCT).json()
    assert overview["cost_of_goods_sold"]["value"] == "200000.00"
    assert overview["gross_profit"]["value"] == "50000.00"


def test_pack_size_can_be_defined_through_another_pack(api):
    product_id = _txn(api, "purchase", 5_000, product_name="1kg sugar")["product_id"]

    # A sack is 2 cartons, but a carton's weight isn't known yet, so it can't be defined.
    res = _define(api, product_id, "sack", 2, "carton")
    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "How many kg are in one carton? Define that first."

    assert _define(api, product_id, "carton", 10, "kg").status_code == 201
    res = _define(api, product_id, "sack", 2, "carton")
    assert res.status_code == 201, res.text
    assert res.json()["units"] == [
        {"unit": "carton", "base_quantity": "10.000000"},
        {"unit": "sack", "base_quantity": "20.000000"},
    ]


def test_standard_units_convert_without_any_setup(api):
    product_id = _txn(api, "purchase", 1_500, product_name="1kg sugar")["product_id"]
    grams = _txn(api, "sale", 750, "2026-10-03", product_name="500g sugar")
    assert (grams["quantity"], grams["unit"]) == ("0.5000", "kg")
    assert grams["product_id"] == product_id


def test_base_unit_cannot_change_once_quantities_exist(api):
    product_id = _txn(api, "purchase", 10_000, product_name="Rice", quantity="2", unit="bag")[
        "product_id"
    ]

    res = api.patch(f"/products/{product_id}", json={"unit": "kg"})
    assert res.status_code == 409, res.text
    assert "Define the new unit as a pack size" in res.json()["detail"]

    res = api.patch(f"/products/{product_id}", json={"unit": "Bags"})
    assert res.status_code == 200, res.text
    assert res.json()["unit"] == "bag"


def test_correcting_a_typed_quantity_recomputes_the_base_quantity(api):
    txn = _txn(api, "purchase", 200_000, product_name="50kg rice")
    _define(api, txn["product_id"], "bag", 50, "kg")
    sale = _txn(api, "sale", 250_000, "2026-10-03", product_name="one bag rice")
    assert sale["quantity"] == "50.0000"

    fixed = api.patch(
        f"/transactions/{sale['id']}",
        json={"quantity": "2", "unit": "bag", "reason": "two bags, not one"},
    )
    assert fixed.status_code == 200, fixed.text
    body = fixed.json()
    assert (body["quantity"], body["unit"]) == ("100.0000", "kg")
    assert (body["entered_quantity"], body["entered_unit"]) == ("2.0000", "bag")
