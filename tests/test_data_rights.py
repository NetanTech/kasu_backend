"""Export and deletion of a business's data and a person's account (PRD §31)."""

import base64
import hashlib
import uuid

from sqlalchemy import func, select

from app.core.config import get_settings
from app.models import Business, BusinessMember, DeletionReceipt, Transaction, User

NAME = "Mama Nkechi Provisions"
PASSWORD = "correct-horse-1"
CSV = b"Date,Details,Amount\n10/10/2026,keke,500\n"


def _register(client, email: str) -> dict[str, str]:
    res = client.post(
        "/v1/auth/register",
        json={"email": email, "password": PASSWORD, "full_name": email.split("@")[0]},
    )
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _join(client, api, role: str) -> tuple[dict[str, str], str]:
    """Invite a new person with `role`, have them sign up and accept. Returns (headers, id)."""
    email = f"{role}-{uuid.uuid4().hex[:6]}@example.com"
    invite = api.post("/invitations", json={"email": email, "role": role})
    assert invite.status_code == 201, invite.text
    headers = _register(client, email)
    accepted = client.post(
        "/v1/invitations/accept", json={"token": invite.json()["token"]}, headers=headers
    )
    assert accepted.status_code == 200, accepted.text
    return headers, client.get("/v1/auth/me", headers=headers).json()["id"]


def _sale(amount: str = "1000") -> dict:
    return {"kind": "sale", "amount": amount, "occurred_on": "2026-10-05"}


def _delete(client, url: str, headers: dict, **body):
    return client.request("DELETE", url, json=body, headers=headers)


# --------------------------------------------------------------------------- business export


def test_owner_exports_the_business_in_a_documented_format(client, api):
    api.post("/transactions", json=_sale())
    batch = api.post("/imports", files={"file": ("statement.csv", CSV)}).json()

    res = api.get("/export")
    assert res.status_code == 200, res.text
    assert res.headers["content-disposition"].startswith('attachment; filename="kasu-business-')

    data = res.json()
    assert data["format"] == "kasu.business-export"
    assert data["format_version"] == 1
    assert data["business"]["name"] == NAME
    assert [m["role"] for m in data["members"]] == ["owner"]
    assert len(data["transactions"]) == 1
    assert data["transactions"][0]["events"], "a transaction carries its history"
    assert data["record_counts"]["transactions"] == 1
    assert data["record_counts"]["import_rows"] == len(data["imports"][0]["rows"])

    [imported] = data["imports"]
    assert imported["id"] == batch["id"]
    assert "storage_path" not in imported, "server file layout is not business data"
    source = imported["source_file"]
    assert source["available"] is True
    assert base64.b64decode(source["content_base64"]) == CSV
    assert source["sha256"] == hashlib.sha256(CSV).hexdigest()

    assert "password_hash" not in res.text


def test_only_the_owner_can_export_or_delete_the_business(client, api):
    for role in ("admin", "member", "viewer"):
        headers, _ = _join(client, api, role)
        assert client.get(f"{api.base}/export", headers=headers).status_code == 403
        assert _delete(client, api.base, headers, confirm_name=NAME).status_code == 403

    assert api.get("/transactions").status_code == 200  # still there


# --------------------------------------------------------------------------- business deletion


def test_business_delete_needs_the_exact_name(client, api):
    res = _delete(client, api.base, api.headers, confirm_name="mama nkechi provisions")
    assert res.status_code == 422
    assert api.get("/transactions").status_code == 200


def test_owner_deletes_the_business_its_records_and_its_files(client, api, business, db):
    api.post("/transactions", json=_sale())
    api.post("/transactions", json=_sale("300"))
    api.post("/imports", files={"file": ("statement.csv", CSV)})
    folder = get_settings().upload_dir / business
    assert folder.exists(), "the upload is on disk before deletion"

    res = _delete(client, api.base, api.headers, confirm_name=NAME)
    assert res.status_code == 200, res.text
    receipt = res.json()
    assert receipt["deleted"] is True
    assert receipt["record_counts"]["transactions"] == 2
    assert receipt["record_counts"]["transaction_events"] >= 2
    assert receipt["record_counts"]["import_batches"] == 1
    assert receipt["record_counts"]["members"] == 1

    assert api.get("/transactions").status_code == 404
    assert not folder.exists()
    assert db.get(Business, uuid.UUID(business)) is None
    assert db.scalar(select(func.count()).select_from(Transaction)) == 0

    stored = db.get(DeletionReceipt, uuid.UUID(receipt["receipt_id"]))
    assert stored.subject == "business"
    assert stored.subject_id == uuid.UUID(business)


# --------------------------------------------------------------------------- account export


def test_account_export_has_my_data_but_no_credentials(client, auth):
    res = client.get("/v1/auth/me/export", headers=auth)
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["format"] == "kasu.user-export"
    assert data["account"]["full_name"] == "Ada Obi"
    assert "password_hash" not in data["account"]
    assert data["memberships"] == []
    assert "password_hash" not in res.text


# --------------------------------------------------------------------------- account deletion


def test_owner_must_hand_over_before_deleting_the_account(client, api, auth):
    res = _delete(client, "/v1/auth/me", auth, password=PASSWORD)
    assert res.status_code == 409
    assert res.json()["detail"]["businesses"] == [NAME]
    assert client.get("/v1/auth/me", headers=auth).status_code == 200


def test_account_delete_needs_the_password(client, auth):
    res = _delete(client, "/v1/auth/me", auth, password="not-my-password-1")
    assert res.status_code == 403
    assert client.get("/v1/auth/me", headers=auth).status_code == 200


def test_member_deletes_account_and_the_business_keeps_its_records(client, api, business, db):
    headers, member_id = _join(client, api, "member")
    email = client.get("/v1/auth/me", headers=headers).json()["email"]
    created = client.post(f"{api.base}/transactions", json=_sale(), headers=headers)
    assert created.status_code in (200, 201), created.text

    res = _delete(client, "/v1/auth/me", headers, password=PASSWORD)
    assert res.status_code == 200, res.text
    assert res.json()["record_counts"]["memberships"] == 1

    # The person is gone from the account side.
    user = db.get(User, uuid.UUID(member_id))
    assert user.email.startswith("deleted-")
    assert user.email != email
    assert user.full_name == "Deleted user"
    assert user.is_active is False
    memberships = db.scalar(
        select(func.count()).select_from(BusinessMember).where(BusinessMember.user_id == user.id)
    )
    assert memberships == 0
    assert client.get("/v1/auth/me", headers=headers).status_code in (401, 403)
    assert (
        client.post("/v1/auth/login", json={"email": email, "password": PASSWORD}).status_code
        >= 400
    )

    # The records they entered belong to the business and stay with it.
    assert db.scalar(select(func.count()).select_from(Transaction)) == 1
    assert db.get(Business, uuid.UUID(business)) is not None

    # The email is free again.
    _register(client, email)
