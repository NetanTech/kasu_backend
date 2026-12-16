"""Item 16: login and invitation endpoints are rate limited, and every refusal is logged."""

import secrets
from datetime import timedelta

from sqlalchemy import select
from starlette.requests import Request

from app.models import AccessDenial
from app.models.enums import Plan
from app.services import billing, ratelimit
from tests.conftest import register

PASSWORD = "correct-horse-1"


def _login(client, email: str, password: str = "wrong-password-1"):
    return client.post("/v1/auth/login", json={"email": email, "password": password})


def test_repeated_wrong_passwords_lock_that_email_only(client, db):
    email = "victim@example.com"
    register(client, email)
    for _ in range(10):
        assert _login(client, email).status_code == 401

    refused = _login(client, email, PASSWORD)  # even the right password waits
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) > 0

    other = "other@example.com"
    register(client, other)
    assert _login(client, other, PASSWORD).status_code == 200

    logged = db.scalars(select(AccessDenial).where(AccessDenial.reason == "rate_limited")).all()
    assert logged, "a refused login is recorded like every other refusal (KASU-002)"
    assert {row.status_code for row in logged} == {429}


def test_successful_logins_never_count_against_the_limit(client):
    email = "steady@example.com"
    register(client, email)
    for _ in range(12):
        assert _login(client, email, PASSWORD).status_code == 200


def test_failures_from_one_ip_are_limited_across_emails(client):
    for n in range(50):
        assert _login(client, f"ghost-{n}@example.com").status_code == 401

    register(client, "real@example.com")
    assert _login(client, "real@example.com", PASSWORD).status_code == 429


def test_the_limit_resets_when_the_window_ends(client, monkeypatch):
    email = "patient@example.com"
    register(client, email)
    for _ in range(10):
        _login(client, email)
    assert _login(client, email, PASSWORD).status_code == 429

    later = ratelimit._now() + timedelta(minutes=16)
    monkeypatch.setattr(ratelimit, "_now", lambda: later)
    assert _login(client, email, PASSWORD).status_code == 200


def test_invitation_preview_is_limited_per_ip(client):
    token = secrets.token_urlsafe(32)
    for _ in range(30):
        assert client.post("/v1/invitations/preview", json={"token": token}).status_code != 429
    assert client.post("/v1/invitations/preview", json={"token": token}).status_code == 429


def test_inviting_is_limited_per_user(client, api, monkeypatch):
    # Seats are a plan limit, tested in test_billing. Lift them here so this test measures the
    # rate limit alone.
    monkeypatch.setitem(billing.PLAN_LIMITS, Plan.BUSINESS, billing.Limits(25_000, 200, True, True))
    for n in range(50):
        res = api.post("/invitations", json={"email": f"guest-{n}@example.com", "role": "member"})
        assert res.status_code == 201, res.text
    res = api.post("/invitations", json={"email": "guest-50@example.com", "role": "member"})
    assert res.status_code == 429
    assert res.json() == {"detail": "Too many attempts. Please wait before trying again."}


def _request(headers: list[tuple[bytes, bytes]], peer: str) -> Request:
    return Request(
        {"type": "http", "headers": headers, "client": (peer, 50000), "method": "POST", "path": "/"}
    )


def test_forwarded_for_is_ignored_unless_a_proxy_is_trusted(monkeypatch):
    from app.core.config import Settings

    spoofed = _request([(b"x-forwarded-for", b"203.0.113.9")], peer="10.0.0.1")
    assert ratelimit.client_ip(spoofed) == "10.0.0.1"

    monkeypatch.setattr(ratelimit, "get_settings", lambda: Settings(trust_forwarded_for=True))
    assert ratelimit.client_ip(spoofed) == "203.0.113.9"
