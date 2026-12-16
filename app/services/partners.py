"""Partners, their keys, grants and the Business Health Profile (PRD §29.1).

Access to a business's data by a partner needs three things at once, checked on every request:
1. the partner is active and its key is valid;
2. the business has an active grant to that partner for the purpose;
3. the business still consents to that purpose (withdrawing consent cuts access immediately).

Refusals are logged as access denials (KASU-002); successful reads are logged in `partner_access`.
"""

import hashlib
import secrets
import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import local_today
from app.models import Business, Partner, PartnerAccess, PartnerApiKey, PartnerGrant
from app.models.base import utcnow
from app.models.enums import BUSINESS_PURPOSES, ConsentPurpose
from app.services import analytics
from app.services.consent import is_granted
from app.services.intelligence import build_snapshot, health_from
from app.services.team import audit

KEY_PREFIX = "kasu_pk_"
PROFILE_FORMAT = "kasu.health-profile"
PROFILE_FORMAT_VERSION = 1
# The purpose a Business Health Profile is released under (PRD §29.1: pre-loan assessment,
# borrower monitoring, loan renewal). Other purposes get their own endpoints later.
PROFILE_PURPOSE = ConsentPurpose.LENDING_ASSESSMENT
MAX_PROFILE_DAYS = 366


class PartnerError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def create_partner(db: Session, name: str, kind: str) -> Partner:
    partner = Partner(name=name.strip(), kind=kind, status="active")
    db.add(partner)
    db.flush()
    return partner


def issue_key(db: Session, partner: Partner) -> str:
    """A new key for the partner. Returned once: only its hash is stored."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    db.add(PartnerApiKey(partner_id=partner.id, key_hash=hash_key(key), prefix=key[:14]))
    db.flush()
    return key


def authenticate(db: Session, key: str) -> Partner | None:
    """The active partner this key belongs to, or None. Partner tables have no tenant."""
    if not key.startswith(KEY_PREFIX):
        return None
    row = db.execute(
        select(Partner)
        .join(PartnerApiKey, PartnerApiKey.partner_id == Partner.id)
        .where(
            PartnerApiKey.key_hash == hash_key(key),
            PartnerApiKey.revoked_at.is_(None),
            Partner.status == "active",
        )
    ).scalar_one_or_none()
    return row


def active_grant(
    db: Session, business_id: uuid.UUID, partner_id: uuid.UUID, purpose: ConsentPurpose
) -> PartnerGrant | None:
    return db.scalar(
        select(PartnerGrant).where(
            PartnerGrant.business_id == business_id,
            PartnerGrant.partner_id == partner_id,
            PartnerGrant.purpose == purpose,
            PartnerGrant.revoked_at.is_(None),
        )
    )


def grant(
    db: Session,
    business_id: uuid.UUID,
    partner: Partner,
    purpose: ConsentPurpose,
    actor_id: uuid.UUID,
) -> PartnerGrant:
    """Owner action, inside the business's tenant. The business must consent to the purpose
    first, so a grant never outlives the consent it depends on."""
    if purpose not in BUSINESS_PURPOSES:
        raise PartnerError(422, f"'{purpose.value}' can't be granted to a partner")
    if partner.status != "active":
        raise PartnerError(409, "This partner is suspended")
    if not is_granted(db, business_id, purpose):
        raise PartnerError(
            409, f"Grant '{purpose.value}' in the business consents before sharing it"
        )
    if active_grant(db, business_id, partner.id, purpose) is not None:
        raise PartnerError(409, "This partner already has this grant")
    row = PartnerGrant(
        business_id=business_id,
        partner_id=partner.id,
        purpose=purpose,
        granted_by=actor_id,
    )
    db.add(row)
    db.flush()
    audit(
        db,
        business_id,
        actor_id,
        "partner.granted",
        partner_id=str(partner.id),
        partner=partner.name,
        purpose=purpose.value,
    )
    return row


def revoke(db: Session, business_id: uuid.UUID, grant_id: uuid.UUID, actor_id: uuid.UUID):
    row = db.scalar(
        select(PartnerGrant).where(
            PartnerGrant.id == grant_id, PartnerGrant.business_id == business_id
        )
    )
    if row is None:
        raise PartnerError(404, "Grant not found")
    if row.revoked_at is not None:
        return row
    row.revoked_at = utcnow()
    row.revoked_by = actor_id
    partner = db.get(Partner, row.partner_id)
    audit(
        db,
        business_id,
        actor_id,
        "partner.revoked",
        partner_id=str(row.partner_id),
        partner=partner.name if partner else None,
        purpose=row.purpose.value,
    )
    return row


def record_access(
    db: Session,
    partner: Partner,
    *,
    endpoint: str,
    path: str,
    status_code: int,
    business_id: uuid.UUID | None = None,
    purpose: ConsentPurpose | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    db.add(
        PartnerAccess(
            partner_id=partner.id,
            business_id=business_id,
            purpose=purpose,
            endpoint=endpoint,
            path=path[:500],
            status_code=status_code,
            details=details or {},
        )
    )


def granted_businesses(db: Session, partner: Partner) -> list[dict[str, Any]]:
    """Active grants for this partner, with whether the business still consents to each purpose.
    Runs in system scope (the caller filters by partner); the consent check filters by business."""
    rows = db.execute(
        select(PartnerGrant, Business)
        .join(Business, Business.id == PartnerGrant.business_id)
        .where(PartnerGrant.partner_id == partner.id, PartnerGrant.revoked_at.is_(None))
        .order_by(Business.name, PartnerGrant.created_at)
    ).all()
    return [
        {
            "business_id": business.id,
            "business_name": business.name,
            "purpose": grant_row.purpose,
            "granted_at": grant_row.created_at,
            "access_allowed": is_granted(db, business.id, grant_row.purpose),
        }
        for grant_row, business in rows
    ]


def access_log(db: Session, business_id: uuid.UUID, limit: int) -> list[tuple[PartnerAccess, str]]:
    """Newest first, with each partner's name. Runs in the business's tenant, so it shows only
    that business's reads."""
    return [
        (row, name)
        for row, name in db.execute(
            select(PartnerAccess, Partner.name)
            .join(Partner, Partner.id == PartnerAccess.partner_id)
            .where(PartnerAccess.business_id == business_id)
            .order_by(PartnerAccess.created_at.desc())
            .limit(limit)
        ).all()
    ]


def health_profile(
    db: Session, business: Business, start: date | None, end: date | None
) -> dict[str, Any]:
    """The Business Health Profile (PRD §29.1): the health score with each dimension, its basis
    and its confidence. Figures only: no customer, product or debtor names, and no insights
    (their evidence can name people). Runs in the business's tenant."""
    end = end or local_today()
    start = start or end - timedelta(days=89)
    if start > end:
        raise PartnerError(422, "start must be before end")
    if end - start > timedelta(days=MAX_PROFILE_DAYS):
        raise PartnerError(422, "Date range is too long")
    snapshot = build_snapshot(analytics.LedgerView(db, business.id, end, False), start, end)
    health = health_from(snapshot)
    return {
        "format": PROFILE_FORMAT,
        "format_version": PROFILE_FORMAT_VERSION,
        "generated_at": utcnow(),
        "purpose": PROFILE_PURPOSE.value,
        "business": {
            "id": business.id,
            "name": business.name,
            "sector": business.sector,
            "country": business.country,
            "currency": business.currency,
        },
        "period": {"start": start, "end": end},
        "health": health,
        "note": "Figures are derived from the business's recorded data. Each dimension says how "
        "it was produced. This profile supports, and does not replace, the institution's own "
        "assessment.",
    }
