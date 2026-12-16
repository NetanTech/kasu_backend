"""Item 22: partners read a business's data only through its grant and its live consent, and every
access is logged (PRD §29.1)."""

from datetime import date, timedelta

from sqlalchemy import select

from app.models import AccessDenial, AuditEvent, PartnerAccess, PartnerApiKey
from app.services import partners
from tests.conftest import register

CONSENT = "/consents/lending_assessment"


def _business(client, headers, name="Mama Nkechi Provisions") -> str:
    res = client.post("/v1/businesses", json={"name": name}, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _consent(client, headers, business_id, granted: bool):
    res = client.put(
        f"/v1/businesses/{business_id}{CONSENT}", json={"granted": granted}, headers=headers
    )
    assert res.status_code == 200, res.text


def _partner(db, name="Mainstreet MFB", kind="institution"):
    partner = partners.create_partner(db, name, kind)
    key = partners.issue_key(db, partner)
    db.commit()
    return partner, key


def _grant(client, headers, business_id, partner, purpose="lending_assessment"):
    return client.post(
        f"/v1/businesses/{business_id}/partner-grants",
        json={"partner_id": str(partner.id), "purpose": purpose},
        headers=headers,
    )


def _profile(client, key, business_id, **params):
    return client.get(
        f"/v1/partner/businesses/{business_id}/health-profile",
        params=params or {"start": (date.today() - timedelta(days=30)).isoformat()},
        headers={"Authorization": f"Bearer {key}"},
    )


def _record_sales(client, headers, business_id):
    for days_ago, amount in ((3, "25000"), (10, "18000")):
        res = client.post(
            f"/v1/businesses/{business_id}/transactions",
            json={
                "kind": "sale",
                "occurred_on": (date.today() - timedelta(days=days_ago)).isoformat(),
                "amount": amount,
                "product_name": "Rice",
                "quantity": "1",
                "counterparty_name": "Mrs Bello",
            },
            headers=headers,
        )
        assert res.status_code == 201, res.text


def _owner_with_consent(client, business_name="Mama Nkechi Provisions"):
    headers = register(client)
    business_id = _business(client, headers, business_name)
    _consent(client, headers, business_id, True)
    return headers, business_id


def test_a_key_is_stored_only_as_a_hash(db):
    partner, key = _partner(db)
    stored = db.scalars(select(PartnerApiKey)).one()
    assert stored.key_hash == partners.hash_key(key)
    assert key not in stored.key_hash
    assert partners.authenticate(db, key).id == partner.id
    assert partners.authenticate(db, "kasu_pk_wrong") is None
    assert partners.authenticate(db, key.removeprefix("kasu_pk_")) is None


def test_a_grant_needs_the_businesss_consent_first(client, db):
    headers = register(client)
    business_id = _business(client, headers)
    partner, _ = _partner(db)

    refused = _grant(client, headers, business_id, partner)
    assert refused.status_code == 409
    assert "consents" in refused.json()["detail"]

    _consent(client, headers, business_id, True)
    granted = _grant(client, headers, business_id, partner)
    assert granted.status_code == 201, granted.text
    assert granted.json()["partner_name"] == "Mainstreet MFB"
    assert _grant(client, headers, business_id, partner).status_code == 409  # already granted


def test_a_partner_reads_the_profile_only_with_a_grant(client, db):
    headers, business_id = _owner_with_consent(client)
    _record_sales(client, headers, business_id)
    partner, key = _partner(db)

    refused = _profile(client, key, business_id)
    assert refused.status_code == 403
    denial = db.scalars(select(AccessDenial).where(AccessDenial.reason == "not_granted")).one()
    assert denial.details["partner_id"] == str(partner.id)
    assert denial.status_code == 403

    assert _grant(client, headers, business_id, partner).status_code == 201
    res = _profile(client, key, business_id)
    assert res.status_code == 200, res.text
    document = res.json()
    assert document["format"] == "kasu.health-profile"
    assert document["business"]["name"] == "Mama Nkechi Provisions"
    assert {d["key"] for d in document["health"]["dimensions"]} >= {"revenue", "profitability"}
    for dimension in document["health"]["dimensions"]:
        assert "basis" in dimension  # every figure says how it was produced


def test_the_profile_carries_figures_not_names(client, db):
    """Data minimisation: no customer, product or debtor names leave KASU in the profile."""
    headers, business_id = _owner_with_consent(client)
    _record_sales(client, headers, business_id)
    partner, key = _partner(db)
    _grant(client, headers, business_id, partner)

    text = _profile(client, key, business_id).text
    assert "Mrs Bello" not in text
    assert "Rice" not in text
    assert "insights" not in text


def test_withdrawing_consent_cuts_access_at_once(client, db):
    headers, business_id = _owner_with_consent(client)
    partner, key = _partner(db)
    _grant(client, headers, business_id, partner)
    assert _profile(client, key, business_id).status_code == 200

    _consent(client, headers, business_id, False)

    res = _profile(client, key, business_id)
    assert res.status_code == 403
    assert db.scalars(select(AccessDenial).where(AccessDenial.reason == "consent_required")).one()
    listing = client.get("/v1/partner/businesses", headers={"Authorization": f"Bearer {key}"})
    assert listing.json()[0]["access_allowed"] is False


def test_revoking_a_grant_cuts_access(client, db):
    headers, business_id = _owner_with_consent(client)
    partner, key = _partner(db)
    grant = _grant(client, headers, business_id, partner).json()
    assert _profile(client, key, business_id).status_code == 200

    revoked = client.delete(
        f"/v1/businesses/{business_id}/partner-grants/{grant['id']}", headers=headers
    )
    assert revoked.status_code == 200
    assert revoked.json()["revoked_at"] is not None

    assert _profile(client, key, business_id).status_code == 403
    assert db.scalars(select(AccessDenial).where(AccessDenial.reason == "not_granted")).all()
    assert db.scalars(select(AuditEvent).where(AuditEvent.action == "partner.revoked")).one()


def test_a_partner_sees_only_businesses_that_granted_it(client, db):
    headers_a, business_a = _owner_with_consent(client, "Shop A")
    headers_b, business_b = _owner_with_consent(client, "Shop B")
    partner, key = _partner(db, "Mainstreet MFB")
    other, other_key = _partner(db, "Other Bank")
    _grant(client, headers_a, business_a, partner)

    listing = client.get("/v1/partner/businesses", headers={"Authorization": f"Bearer {key}"})
    assert [row["business_name"] for row in listing.json()] == ["Shop A"]

    assert _profile(client, key, business_b).status_code == 403  # no grant from Shop B
    assert _profile(client, other_key, business_a).status_code == 403  # no grant to Other Bank
    empty = client.get("/v1/partner/businesses", headers={"Authorization": f"Bearer {other_key}"})
    assert empty.json() == []


def test_bad_keys_are_refused_and_logged(client, db):
    headers, business_id = _owner_with_consent(client)
    partner, key = _partner(db)
    _grant(client, headers, business_id, partner)

    assert client.get("/v1/partner/businesses").status_code == 401
    assert _profile(client, "kasu_pk_nope", business_id).status_code == 401
    user_token = headers["Authorization"].removeprefix("Bearer ")
    assert _profile(client, user_token, business_id).status_code == 401

    partner.status = "suspended"
    db.commit()
    assert _profile(client, key, business_id).status_code == 401
    refusals = db.scalars(select(AccessDenial).where(AccessDenial.reason == "invalid_partner_key"))
    assert len(refusals.all()) == 4


def test_every_successful_read_is_logged_for_the_business(client, db):
    headers, business_id = _owner_with_consent(client)
    partner, key = _partner(db)
    _grant(client, headers, business_id, partner)
    assert _profile(client, key, business_id).status_code == 200
    client.get("/v1/partner/businesses", headers={"Authorization": f"Bearer {key}"})

    log = client.get(f"/v1/businesses/{business_id}/partner-access", headers=headers).json()
    assert [row["endpoint"] for row in log] == ["health-profile"]
    assert log[0]["partner_name"] == "Mainstreet MFB"
    assert log[0]["purpose"] == "lending_assessment"

    # The listing spans businesses, so it isn't attributed to one business's log.
    recorded = db.scalars(select(PartnerAccess).where(PartnerAccess.endpoint == "list-businesses"))
    assert [row.business_id for row in recorded] == [None]


def test_the_owners_access_log_is_theirs_alone(client, db):
    headers_a, business_a = _owner_with_consent(client, "Shop A")
    headers_b, business_b = _owner_with_consent(client, "Shop B")
    partner, key = _partner(db)
    _grant(client, headers_a, business_a, partner)
    assert _profile(client, key, business_a).status_code == 200

    assert client.get(f"/v1/businesses/{business_b}/partner-access", headers=headers_b).json() == []
    assert (
        len(client.get(f"/v1/businesses/{business_a}/partner-access", headers=headers_a).json())
        == 1
    )
