"""Catalogue products can be added from settings, not only by recording a sale."""


def test_create_product_adds_it_to_the_catalogue(api):
    created = api.post("/products", json={"name": "Garri", "unit": "Bags", "category": "Staples"})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "Garri"
    assert body["unit"] == "bag"
    assert body["category"] == "Staples"

    listed = api.get("/products").json()
    assert [row["name"] for row in listed] == ["Garri"]

    again = api.post("/products", json={"name": "garri"})
    assert again.status_code == 409, again.text
