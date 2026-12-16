"""Partner keys are rate limited per key, and refusals are logged with the partner (PRD §29.1)."""

from sqlalchemy import select

from app.core.config import Settings
from app.models import AccessDenial
from app.services import ratelimit
from tests.test_partners import _grant, _owner_with_consent, _partner, _profile


def _limit_to(monkeypatch, per_minute: int) -> None:
    monkeypatch.setattr(
        ratelimit, "get_settings", lambda: Settings(partner_requests_per_minute=per_minute)
    )


def test_a_partner_key_is_limited_and_the_refusal_is_logged(client, db, monkeypatch):
    _limit_to(monkeypatch, 3)
    partner, key = _partner(db)
    headers, business_id = _owner_with_consent(client)
    assert _grant(client, headers, business_id, partner).status_code == 201

    for _ in range(3):
        assert _profile(client, key, business_id).status_code == 200

    refused = _profile(client, key, business_id)
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) > 0

    denial = db.scalars(select(AccessDenial).where(AccessDenial.reason == "rate_limited")).one()
    assert denial.status_code == 429
    assert denial.details["partner_id"] == str(partner.id)


def test_another_partner_has_its_own_allowance(client, db, monkeypatch):
    _limit_to(monkeypatch, 2)
    _, business_id = _owner_with_consent(client)
    first, first_key = _partner(db, name="First MFB")
    assert first is not None

    for _ in range(2):
        _profile(client, first_key, business_id)
    assert _profile(client, first_key, business_id).status_code == 429

    # A second partner is still inside its own allowance, so it reaches the grant check (403).
    _, second_key = _partner(db, name="Second MFB")
    assert _profile(client, second_key, business_id).status_code == 403
