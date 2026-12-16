"""Consent (PRD §31): who agreed to what, for which purpose, and the checks that rely on it.

Every decision is a new `ConsentRecord`. A business's decisions are also written to the audit
log, so the owner can see who changed them and when.
"""

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.tenancy import system_scope
from app.models import ConsentRecord, User
from app.models.enums import (
    BUSINESS_PURPOSES,
    NON_WITHDRAWABLE,
    PERSON_PURPOSES,
    ConsentPurpose,
)
from app.services.security import AccessDenied
from app.services.team import audit

# The version of the terms and privacy notice that people accept at sign-up. Bump it when the
# text changes. Each record keeps the version it was given against.
POLICY_VERSION = "2026-12-01"


class ConsentError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def record_person(db: Session, user: User, purpose: ConsentPurpose, granted: bool) -> ConsentRecord:
    if purpose not in PERSON_PURPOSES:
        raise ConsentError(422, f"'{purpose.value}' is a business consent, not a personal one")
    if not granted and purpose in NON_WITHDRAWABLE:
        raise ConsentError(
            409,
            "The terms can't be withdrawn while the account exists. "
            "To stop using KASU, delete your account (DELETE /v1/auth/me).",
        )
    record = ConsentRecord(
        user_id=user.id,
        business_id=None,
        purpose=purpose,
        granted=granted,
        policy_version=POLICY_VERSION,
    )
    # A person's decision has no business, so it's written in system scope (filtered by user).
    with system_scope(db):
        db.add(record)
        db.flush()
    return record


def record_business(
    db: Session,
    business_id: uuid.UUID,
    actor_id: uuid.UUID,
    purpose: ConsentPurpose,
    granted: bool,
) -> ConsentRecord:
    if purpose not in BUSINESS_PURPOSES:
        raise ConsentError(422, f"'{purpose.value}' is a personal consent, not a business one")
    record = ConsentRecord(
        user_id=actor_id,
        business_id=business_id,
        purpose=purpose,
        granted=granted,
        policy_version=POLICY_VERSION,
    )
    db.add(record)
    audit(
        db,
        business_id,
        actor_id,
        "consent.granted" if granted else "consent.withdrawn",
        purpose=purpose.value,
    )
    return record


def history(
    db: Session, *, user_id: uuid.UUID | None = None, business_id: uuid.UUID | None = None
) -> list[ConsentRecord]:
    """Every decision for a person (personal ones only) or a business, newest first."""
    stmt = select(ConsentRecord).order_by(ConsentRecord.created_at.desc())
    if business_id is not None:
        return list(db.scalars(stmt.where(ConsentRecord.business_id == business_id)))
    # A person's own decisions have no business, so no tenant can see them. Filtered by user.
    with system_scope(db):
        return list(
            db.scalars(
                stmt.where(ConsentRecord.user_id == user_id, ConsentRecord.business_id.is_(None))
            )
        )


def current(
    db: Session,
    purposes: Iterable[ConsentPurpose],
    *,
    user_id: uuid.UUID | None = None,
    business_id: uuid.UUID | None = None,
) -> dict[ConsentPurpose, ConsentRecord]:
    """The latest decision for each purpose that has one. Purposes never decided are absent."""
    wanted = set(purposes)
    latest: dict[ConsentPurpose, ConsentRecord] = {}
    # `history` is newest first, so the first record seen for a purpose is its current state.
    for record in history(db, user_id=user_id, business_id=business_id):
        if record.purpose in wanted and record.purpose not in latest:
            latest[record.purpose] = record
    return latest


def is_granted(db: Session, business_id: uuid.UUID, purpose: ConsentPurpose) -> bool:
    """Has this business granted this purpose, and not withdrawn it since?"""
    latest = db.scalar(
        select(ConsentRecord)
        .where(ConsentRecord.business_id == business_id, ConsentRecord.purpose == purpose)
        .order_by(ConsentRecord.created_at.desc())
        .limit(1)
    )
    return latest is not None and latest.granted


def require_business_consent(
    db: Session,
    business_id: uuid.UUID,
    purpose: ConsentPurpose,
    *,
    details: dict | None = None,
) -> None:
    """The access check for any use of a business's data outside the business (PRD §31).

    Refuses unless the business has granted this purpose. Each purpose is checked on its own:
    consent to one purpose never opens another. `details` adds context to the logged refusal
    (for example, which partner was refused).
    """
    if not is_granted(db, business_id, purpose):
        raise AccessDenied(
            403,
            "This business has not consented to this use of its data",
            reason="consent_required",
            business_id=business_id,
            details={**(details or {}), "purpose": purpose.value},
        )
