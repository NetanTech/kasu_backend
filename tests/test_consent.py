"""Item 15: consent is recorded per person and per business, per purpose, every change is kept,
and the access check refuses a purpose the business hasn't granted."""

import uuid

import pytest

from app.models.enums import ConsentPurpose
from app.services.consent import POLICY_VERSION, is_granted, require_business_consent
from app.services.security import AccessDenied
from tests.conftest import register
from tests.test_team import join

NAME = "Mama Nkechi Provisions"


def _by_purpose(state: dict) -> dict:
    return {p["purpose"]: p for p in state["purposes"]}


# --------------------------------------------------------------------------- a person


def test_signing_up_accepts_the_terms_at_the_current_version(client):
    headers = register(client, "new@example.com")
    state = client.get("/v1/auth/me/consents", headers=headers).json()

    terms = _by_purpose(state)["terms"]
    assert terms["granted"] is True
    assert terms["policy_version"] == POLICY_VERSION
    assert _by_purpose(state)["product_improvement"]["granted"] is False
    assert state["history"][0]["purpose"] == "terms"


def test_a_person_can_opt_in_and_out_and_every_change_is_kept(client):
    headers = register(client, "choice@example.com")
    url = "/v1/auth/me/consents/product_improvement"

    assert client.put(url, json={"granted": True}, headers=headers).json()["granted"] is True
    assert client.put(url, json={"granted": False}, headers=headers).json()["granted"] is False

    state = client.get("/v1/auth/me/consents", headers=headers).json()
    assert _by_purpose(state)["product_improvement"]["granted"] is False
    decisions = [h["granted"] for h in state["history"] if h["purpose"] == "product_improvement"]
    assert decisions == [False, True]  # newest first, nothing overwritten


def test_the_terms_cannot_be_withdrawn(client):
    headers = register(client, "stays@example.com")
    res = client.put("/v1/auth/me/consents/terms", json={"granted": False}, headers=headers)
    assert res.status_code == 409
    assert "delete your account" in res.json()["detail"].lower()


def test_a_business_purpose_is_not_a_personal_consent(client):
    headers = register(client, "wrong-kind@example.com")
    res = client.put(
        "/v1/auth/me/consents/lending_assessment", json={"granted": True}, headers=headers
    )
    assert res.status_code == 422


def test_a_persons_consent_history_is_in_their_account_export(client):
    headers = register(client, "exported@example.com")
    client.put("/v1/auth/me/consents/product_improvement", json={"granted": True}, headers=headers)

    export = client.get("/v1/auth/me/export", headers=headers).json()
    assert {c["purpose"] for c in export["consent_records"]} == {"terms", "product_improvement"}


# --------------------------------------------------------------------------- a business


def test_owner_grants_and_withdraws_a_business_purpose_and_it_is_audited(client, api, business, db):
    assert api.put("/consents/lending_assessment", json={"granted": True}).status_code == 200
    assert is_granted(db, uuid.UUID(business), ConsentPurpose.LENDING_ASSESSMENT) is True

    state = api.get("/consents").json()
    lending = _by_purpose(state)["lending_assessment"]
    assert lending["granted"] is True and lending["decided_by"] is not None

    api.put("/consents/lending_assessment", json={"granted": False})
    assert is_granted(db, uuid.UUID(business), ConsentPurpose.LENDING_ASSESSMENT) is False

    actions = [e["action"] for e in api.get("/audit-log").json()]
    assert "consent.granted" in actions
    assert "consent.withdrawn" in actions


def test_only_the_owner_can_see_or_change_business_consent(client, api, business):
    for role in ("admin", "member", "viewer"):
        headers, _ = join(client, api, role)
        url = f"{api.base}/consents/lending_assessment"
        assert client.get(f"{api.base}/consents", headers=headers).status_code == 403
        assert client.put(url, json={"granted": True}, headers=headers).status_code == 403


def test_a_personal_purpose_is_not_a_business_consent(api):
    res = api.put("/consents/terms", json={"granted": True})
    assert res.status_code == 422


def test_unused_partner_insights_purpose_is_rejected(api):
    res = api.put("/consents/partner_insights", json={"granted": True})
    assert res.status_code == 422


def test_consent_is_specific_to_purpose_and_to_business(client, api, business, db, auth):
    api.put("/consents/lending_assessment", json={"granted": True})
    bid = uuid.UUID(business)

    assert is_granted(db, bid, ConsentPurpose.LENDING_ASSESSMENT) is True

    other = client.post("/v1/businesses", json={"name": "Another shop"}, headers=auth).json()
    assert is_granted(db, uuid.UUID(other["id"]), ConsentPurpose.LENDING_ASSESSMENT) is False


def test_the_access_check_refuses_until_the_business_grants_that_purpose(api, business, db):
    bid = uuid.UUID(business)
    purpose = ConsentPurpose.LENDING_ASSESSMENT

    with pytest.raises(AccessDenied) as refused:
        require_business_consent(db, bid, purpose)
    assert refused.value.status_code == 403
    assert refused.value.reason == "consent_required"
    assert refused.value.details == {"purpose": "lending_assessment"}

    api.put("/consents/lending_assessment", json={"granted": True})
    require_business_consent(db, bid, purpose)  # no error

    api.put("/consents/lending_assessment", json={"granted": False})
    with pytest.raises(AccessDenied):
        require_business_consent(db, bid, purpose)


def test_business_consent_is_in_the_export_and_the_deletion_receipt(client, api, business):
    api.put("/consents/lending_assessment", json={"granted": True})

    export = api.get("/export").json()
    assert export["record_counts"]["consent_records"] == 1
    assert export["consent_records"][0]["purpose"] == "lending_assessment"

    receipt = client.request(
        "DELETE", api.base, json={"confirm_name": NAME}, headers=api.headers
    ).json()
    assert receipt["record_counts"]["consent_records"] == 1
