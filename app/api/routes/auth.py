import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.responses import json_download
from app.core.db import get_db
from app.core.security import create_token, decode_token, hash_password, verify_password
from app.core.tenancy import system_scope
from app.models import User
from app.models.enums import ConsentPurpose
from app.schemas.auth import LoginIn, RefreshIn, RegisterIn, TokenOut, UserOut
from app.schemas.deletion import DeletionOut, UserDeleteIn
from app.services import consent
from app.services.deletion import delete_account, owned_businesses
from app.services.export import user_export
from app.services.ratelimit import client_ip, ensure_not_limited, login_limits, record_failures
from app.services.security import AccessDenied

router = APIRouter(prefix="/auth", tags=["auth"])


def _tokens(user: User) -> TokenOut:
    return TokenOut(
        access_token=create_token(user.id, "access"),
        refresh_token=create_token(user.id, "refresh"),
    )


@router.post("/register", response_model=TokenOut, status_code=status.HTTP_201_CREATED)
def register(body: RegisterIn, db: Session = Depends(get_db)) -> TokenOut:
    email = body.email.lower()
    if db.scalar(select(User).where(func.lower(User.email) == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    user = User(
        email=email,
        full_name=body.full_name.strip(),
        phone=body.phone,
        password_hash=hash_password(body.password),
    )
    db.add(user)
    db.flush()
    # Signing up accepts the terms and privacy notice at the current version (PRD §31).
    consent.record_person(db, user, ConsentPurpose.TERMS, granted=True)
    db.commit()
    return _tokens(user)


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)) -> TokenOut:
    limits = login_limits(body.email, client_ip(request))
    ensure_not_limited(limits)  # checked before any password is verified
    user = db.scalar(select(User).where(func.lower(User.email) == body.email.lower()))
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        record_failures(limits)
        raise AccessDenied(
            status.HTTP_401_UNAUTHORIZED,
            "Incorrect email or password",
            reason="login_failed",
            user_id=user.id if user else None,
            details={"email": body.email.lower()},
        )
    return _tokens(user)


@router.post("/refresh", response_model=TokenOut)
def refresh(body: RefreshIn, db: Session = Depends(get_db)) -> TokenOut:
    try:
        user_id = decode_token(body.refresh_token, "refresh")
    except jwt.InvalidTokenError:
        raise AccessDenied(
            status.HTTP_401_UNAUTHORIZED, "Invalid refresh token", reason="invalid_token"
        ) from None
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise AccessDenied(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid refresh token",
            reason="inactive_user" if user else "invalid_token",
            user_id=user.id if user else None,
        )
    return _tokens(user)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)) -> User:
    return user


@router.get("/me/export")
def export_me(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> JSONResponse:
    """Everything KASU holds about you, as one JSON file (PRD §31)."""
    # Spans every business you're on, filtered by your user id inside user_export.
    with system_scope(db):
        document = user_export(db, user)
    return json_download(document, f"kasu-account-{user.id}.json")


@router.delete("/me", response_model=DeletionOut)
def delete_me(
    body: UserDeleteIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DeletionOut:
    """Delete your account. Your name, email and login are removed; records you entered for a
    business stay with that business. You must hand over or delete businesses you own first."""
    if not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Password is incorrect")
    # Spans every business you're on, and every statement is filtered by your user id.
    with system_scope(db):
        owned = owned_businesses(db, user)
        if owned:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "message": "Hand over ownership or delete these businesses before deleting "
                    "your account.",
                    "businesses": [b.name for b in owned],
                },
            )
        receipt = delete_account(db, user)
        db.commit()
    return DeletionOut(receipt_id=receipt.id, record_counts=receipt.record_counts)
