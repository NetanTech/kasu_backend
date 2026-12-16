"""Offline sync status and D7 conflict handling (PRD §7.4)."""

from tests.test_team import join

OCT = {"start": "2026-10-01", "end": "2026-10-31"}


def _sale(api, amount="1000.00", client_ref=None, **extra):
    body = {"kind": "sale", "amount": amount, "occurred_on": "2026-10-10", **extra}
    if client_ref:
        body["client_ref"] = client_ref
    res = api.post("/transactions", json=body)
    assert res.status_code == 201, res.text
    return res.json()


def test_create_with_client_ref_is_queryable(api):
    txn = _sale(api, client_ref="offline-1")
    rows = api.get("/sync", params={"client_ref": "offline-1"}).json()
    assert len(rows) == 1
    assert rows[0]["status"] == "accepted"
    assert rows[0]["op"] == "create"
    assert rows[0]["entity_id"] == txn["id"]
    assert rows[0]["client_ref"] == "offline-1"


def test_stale_material_edit_by_staff_needs_review(client, api):
    txn = _sale(api, amount="5000.00")
    # Owner bumps the version first.
    assert (
        api.patch(f"/transactions/{txn['id']}", json={"description": "server edit"}).status_code
        == 200
    )

    staff, _ = join(client, api, "member")
    res = client.patch(
        f"{api.base}/transactions/{txn['id']}",
        json={
            "amount": "9000.00",
            "base_version": 1,
            "client_ref": "staff-offline-amt",
            "reason": "offline correction",
        },
        headers=staff,
    )
    assert res.status_code == 409, res.text
    body = res.json()["detail"]
    assert body["status"] == "needs_review"
    assert "sync_operation_id" in body

    # Amount unchanged on the server.
    current = api.get(f"/transactions/{txn['id']}").json()
    assert current["amount"] == "5000.00"
    assert current["version"] == 2  # only the description bump

    inbox = api.get("/sync", params={"status": "needs_review"}).json()
    assert any(r["id"] == body["sync_operation_id"] for r in inbox)


def test_owner_wins_material_conflict(api):
    txn = _sale(api, amount="2000.00")
    bumped = api.patch(f"/transactions/{txn['id']}", json={"description": "first"}).json()
    assert bumped["version"] == 2

    res = api.patch(
        f"/transactions/{txn['id']}",
        json={
            "amount": "2500.00",
            "base_version": 1,
            "client_ref": "owner-offline",
            "reason": "owner fix",
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["amount"] == "2500.00"

    rows = api.get("/sync", params={"client_ref": "owner-offline"}).json()
    assert rows[0]["status"] == "accepted"
    assert rows[0]["resolution"]["outcome"] == "owner_won"
    assert rows[0]["server_snapshot"] is not None


def test_non_material_conflict_last_writer_wins(api):
    txn = _sale(api)
    api.patch(f"/transactions/{txn['id']}", json={"description": "A"})
    res = api.patch(
        f"/transactions/{txn['id']}",
        json={"description": "B", "base_version": 1, "client_ref": "desc-offline"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["description"] == "B"
    rows = api.get("/sync", params={"client_ref": "desc-offline"}).json()
    assert rows[0]["resolution"]["outcome"] == "last_writer_wins"


def test_resolve_keep_server_and_apply_client(client, api):
    txn = _sale(api, amount="1000.00")
    api.patch(f"/transactions/{txn['id']}", json={"description": "bump"})

    staff, _ = join(client, api, "member")
    conflict = client.patch(
        f"{api.base}/transactions/{txn['id']}",
        json={"amount": "7777.00", "base_version": 1, "client_ref": "to-resolve"},
        headers=staff,
    ).json()["detail"]
    op_id = conflict["sync_operation_id"]

    kept = api.post(f"/sync/{op_id}/resolve", json={"action": "keep_server"}).json()
    assert kept["status"] == "resolved"
    assert api.get(f"/transactions/{txn['id']}").json()["amount"] == "1000.00"

    # New conflict for apply_client
    api.patch(f"/transactions/{txn['id']}", json={"description": "bump2"})
    conflict2 = client.patch(
        f"{api.base}/transactions/{txn['id']}",
        json={"amount": "8888.00", "base_version": 2, "client_ref": "to-apply"},
        headers=staff,
    ).json()["detail"]
    applied = api.post(
        f"/sync/{conflict2['sync_operation_id']}/resolve", json={"action": "apply_client"}
    )
    assert applied.status_code == 200, applied.text
    assert api.get(f"/transactions/{txn['id']}").json()["amount"] == "8888.00"
