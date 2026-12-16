"""Rate limits for endpoints that can be abused by guessing or enumeration (PRD §31-32).

Counters live in Postgres, so every API worker sees the same numbers. Windows are fixed and
clock-aligned: a count covers one window and starts again at zero when the next one begins.
A refusal is an `AccessDenied` (429 with `Retry-After`), so it is logged like every other refusal
(KASU-002).
"""

import hashlib
import random
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Request, status
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models import RateLimitHit
from app.services.security import AccessDenied

LOGIN_WINDOW = 15 * 60
INVITE_PUBLIC_WINDOW = 10 * 60
INVITE_CREATE_WINDOW = 60 * 60
PARTNER_WINDOW = 60

# Old windows are pruned now and then. Anything older than this is no longer read.
_KEEP = timedelta(days=2)
_PRUNE_ONE_IN = 100


@dataclass(frozen=True)
class Limit:
    bucket: str  # a name, safe to log
    value: str  # an email, an IP or a user id. Hashed before it is stored.
    limit: int
    window: int

    @property
    def key(self) -> str:
        return hashlib.sha256(f"{self.bucket}|{self.value}".encode()).hexdigest()


def login_limits(email: str, ip: str) -> list[Limit]:
    """Failed logins only: a correct password is never refused, and successes don't count."""
    settings = get_settings()
    return [
        Limit("login:email", email.lower(), settings.login_failures_per_email, LOGIN_WINDOW),
        Limit("login:ip", ip, settings.login_failures_per_ip, LOGIN_WINDOW),
    ]


def invite_public_limits(ip: str) -> list[Limit]:
    """Invitation preview and accept: every attempt counts, the token is the only credential."""
    settings = get_settings()
    return [
        Limit(
            "invite:public:ip",
            ip,
            settings.invite_public_attempts_per_ip,
            INVITE_PUBLIC_WINDOW,
        )
    ]


def invite_create_limits(user_id: uuid.UUID) -> list[Limit]:
    settings = get_settings()
    return [
        Limit(
            "invite:create:user",
            str(user_id),
            settings.invite_creates_per_user,
            INVITE_CREATE_WINDOW,
        )
    ]


def partner_limits(partner_id: uuid.UUID) -> list[Limit]:
    """Every request a partner key makes counts, reads and refusals alike, so a key can't be
    used to probe businesses faster than this."""
    settings = get_settings()
    return [
        Limit(
            "partner:key",
            str(partner_id),
            settings.partner_requests_per_minute,
            PARTNER_WINDOW,
        )
    ]


def client_ip(request: Request) -> str:
    if get_settings().trust_forwarded_for:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
    return request.client.host if request.client else "unknown"


def _now() -> datetime:
    return datetime.now(UTC)


def _window_start(window: int, now: datetime) -> datetime:
    seconds = int(now.timestamp()) // window * window
    return datetime.fromtimestamp(seconds, tz=UTC)


def _refused(
    limit: Limit,
    now: datetime,
    user_id: uuid.UUID | None,
    details: dict[str, str] | None = None,
) -> AccessDenied:
    window_ends = _window_start(limit.window, now) + timedelta(seconds=limit.window)
    retry_after = max(1, int((window_ends - now).total_seconds()) + 1)
    return AccessDenied(
        status.HTTP_429_TOO_MANY_REQUESTS,
        "Too many attempts. Please wait before trying again.",
        reason="rate_limited",
        user_id=user_id,
        details={"bucket": limit.bucket, **(details or {})},
        headers={"Retry-After": str(retry_after)},
    )


def _increment(session: Session, limit: Limit, now: datetime) -> int:
    """Atomic upsert, so concurrent requests can't lose an increment. Returns the new count."""
    stmt = insert(RateLimitHit).values(
        key=limit.key, window_start=_window_start(limit.window, now), count=1
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[RateLimitHit.key, RateLimitHit.window_start],
        set_={"count": RateLimitHit.count + 1},
    ).returning(RateLimitHit.count)
    return session.scalar(stmt)


def _prune(session: Session, now: datetime) -> None:
    if random.randrange(_PRUNE_ONE_IN) == 0:
        session.execute(delete(RateLimitHit).where(RateLimitHit.window_start < now - _KEEP))


def ensure_not_limited(limits: list[Limit], *, user_id: uuid.UUID | None = None) -> None:
    """Refuse before doing the work when a limit is already used up."""
    now = _now()
    with SessionLocal() as session:
        for limit in limits:
            count = session.scalar(
                select(RateLimitHit.count).where(
                    RateLimitHit.key == limit.key,
                    RateLimitHit.window_start == _window_start(limit.window, now),
                )
            )
            if (count or 0) >= limit.limit:
                raise _refused(limit, now, user_id)


def record_failures(limits: list[Limit]) -> None:
    """Count a failed attempt against each limit. Called after the failure is known."""
    now = _now()
    with SessionLocal() as session:
        for limit in limits:
            _increment(session, limit, now)
        _prune(session, now)
        session.commit()


def spend(
    limits: list[Limit],
    *,
    user_id: uuid.UUID | None = None,
    details: dict[str, str] | None = None,
) -> None:
    """Count this attempt, and refuse if any limit is now exceeded. The count is kept even when
    the attempt is refused, so a flood of refused requests stays refused."""
    now = _now()
    exceeded: Limit | None = None
    with SessionLocal() as session:
        for limit in limits:
            if _increment(session, limit, now) > limit.limit and exceeded is None:
                exceeded = limit
        _prune(session, now)
        session.commit()
    if exceeded is not None:
        raise _refused(exceeded, now, user_id, details)
