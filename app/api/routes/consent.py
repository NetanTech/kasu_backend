"""Consent endpoints (PRD §31). A person decides their own consents; only a business's owner
decides the business's."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import BusinessContext, get_current_user, require
from app.core.db import get_db
from app.models import ConsentRecord, User
from app.models.enums import (
    BUSINESS_PURPOSES,
    PERSON_PURPOSES,
    ConsentPurpose,
    Permission,
)
from app.schemas.consent import ConsentHistoryOut, ConsentIn, ConsentOut, ConsentStateOut
from app.services import consent
from app.services.consent import ConsentError

router = APIRouter(prefix="/auth/me/consents", tags=["consent"])
business_router = APIRouter(prefix="/businesses/{business_id}/consents", tags=["consent"])


def _state(db: Session, purposes, **scope) -> ConsentStateOut:
    latest = consent.current(db, purposes, **scope)
    current = []
    for purpose in purposes:
        record = latest.get(purpose)
        current.append(
            ConsentOut(
                purpose=purpose,
                granted=bool(record and record.granted),
                policy_version=record.policy_version if record else None,
                changed_at=record.created_at if record else None,
                decided_by=record.user_id if record else None,
            )
        )
    return ConsentStateOut(
        purposes=current,
        history=[_history(r) for r in consent.history(db, **scope)],
    )


def _history(record: ConsentRecord) -> ConsentHistoryOut:
    return ConsentHistoryOut(
        id=record.id,
        purpose=record.purpose,
        granted=record.granted,
        policy_version=record.policy_version,
        decided_by=record.user_id,
        created_at=record.created_at,
    )


def _one(record: ConsentRecord) -> ConsentOut:
    return ConsentOut(
        purpose=record.purpose,
        granted=record.granted,
        policy_version=record.policy_version,
        changed_at=record.created_at,
        decided_by=record.user_id,
    )


def _refuse(db: Session, exc: ConsentError):
    db.rollback()
    raise HTTPException(exc.status_code, exc.message)


@router.get("", response_model=ConsentStateOut)
def my_consents(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _state(db, PERSON_PURPOSES, user_id=user.id)


@router.put("/{purpose}", response_model=ConsentOut)
def set_my_consent(
    purpose: ConsentPurpose,
    body: ConsentIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConsentOut:
    try:
        record = consent.record_person(db, user, purpose, body.granted)
    except ConsentError as exc:
        _refuse(db, exc)
    db.commit()
    return _one(record)


@business_router.get("", response_model=ConsentStateOut)
def business_consents(
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
):
    return _state(db, BUSINESS_PURPOSES, business_id=ctx.id)


@business_router.put("/{purpose}", response_model=ConsentOut)
def set_business_consent(
    purpose: ConsentPurpose,
    body: ConsentIn,
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> ConsentOut:
    try:
        record = consent.record_business(db, ctx.id, ctx.user.id, purpose, body.granted)
    except ConsentError as exc:
        _refuse(db, exc)
    db.commit()
    return _one(record)
