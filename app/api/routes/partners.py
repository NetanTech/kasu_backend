"""Partner access to businesses (PRD §29.1).

Three routers:
- `router`: the business owner grants and revokes partners (`/businesses/{id}/partner-grants`).
- `access_router`: the owner reads who accessed their data (`/businesses/{id}/partner-access`).
- `partner_router`: partners read businesses that granted them access, authenticated by API key
  (`/partner/...`). Every read is checked against the grant and the business's live consent.
"""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import BusinessContext, require
from app.core.db import get_db
from app.core.tenancy import set_tenant, system_scope
from app.models import Business, Partner, PartnerGrant
from app.models.enums import Permission
from app.schemas.partners import AccessOut, GrantIn, GrantOut, PartnerBusinessOut
from app.services import partners
from app.services.consent import require_business_consent
from app.services.partners import PROFILE_PURPOSE, PartnerError
from app.services.ratelimit import partner_limits, spend
from app.services.security import AccessDenied

router = APIRouter(prefix="/businesses/{business_id}", tags=["partners"])
access_router = APIRouter(prefix="/businesses/{business_id}", tags=["partners"])
partner_router = APIRouter(prefix="/partner", tags=["partner"])

_partner_bearer = HTTPBearer(auto_error=False)


def get_partner(
    creds: HTTPAuthorizationCredentials | None = Depends(_partner_bearer),
    db: Session = Depends(get_db),
) -> Partner:
    partner = partners.authenticate(db, creds.credentials) if creds else None
    if partner is None:
        raise AccessDenied(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid partner key",
            reason="invalid_partner_key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # Counted per partner once the key is known; an unknown key is refused before this.
    spend(partner_limits(partner.id), details={"partner_id": str(partner.id)})
    return partner


def _refuse(db: Session, exc: PartnerError):
    db.rollback()
    raise HTTPException(exc.status_code, exc.message)


def _grant_out(row: PartnerGrant, partner_name: str) -> GrantOut:
    return GrantOut(
        id=row.id,
        partner_id=row.partner_id,
        partner_name=partner_name,
        purpose=row.purpose,
        granted_by=row.granted_by,
        created_at=row.created_at,
        revoked_at=row.revoked_at,
    )


# --------------------------------------------------------------------------- owner


@router.get("/partner-grants", response_model=list[GrantOut])
def list_grants(
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> list[GrantOut]:
    rows = db.execute(
        select(PartnerGrant, Partner.name)
        .join(Partner, Partner.id == PartnerGrant.partner_id)
        .where(PartnerGrant.business_id == ctx.id)
        .order_by(PartnerGrant.created_at.desc())
    ).all()
    return [_grant_out(row, name) for row, name in rows]


@router.post("/partner-grants", response_model=GrantOut, status_code=status.HTTP_201_CREATED)
def create_grant(
    body: GrantIn,
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> GrantOut:
    partner = db.get(Partner, body.partner_id)
    if partner is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Partner not found")
    try:
        row = partners.grant(db, ctx.id, partner, body.purpose, ctx.user.id)
    except PartnerError as exc:
        _refuse(db, exc)
    db.commit()
    return _grant_out(row, partner.name)


@router.delete("/partner-grants/{grant_id}", response_model=GrantOut)
def revoke_grant(
    grant_id: uuid.UUID,
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> GrantOut:
    try:
        row = partners.revoke(db, ctx.id, grant_id, ctx.user.id)
    except PartnerError as exc:
        _refuse(db, exc)
    db.commit()
    partner = db.get(Partner, row.partner_id)
    return _grant_out(row, partner.name if partner else "")


@access_router.get("/partner-access", response_model=list[AccessOut])
def partner_access(
    limit: int = Query(default=50, ge=1, le=200),
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> list[AccessOut]:
    """Every successful read of this business's data by a partner, newest first."""
    return [
        AccessOut(
            id=row.id,
            partner_id=row.partner_id,
            partner_name=name,
            business_id=row.business_id,
            purpose=row.purpose,
            endpoint=row.endpoint,
            status_code=row.status_code,
            created_at=row.created_at,
        )
        for row, name in partners.access_log(db, ctx.id, limit)
    ]


# --------------------------------------------------------------------------- partner


@partner_router.get("/businesses", response_model=list[PartnerBusinessOut])
def my_businesses(
    request: Request,
    partner: Partner = Depends(get_partner),
    db: Session = Depends(get_db),
) -> list[dict]:
    """The businesses that granted this partner access. `access_allowed` is false while the
    business has withdrawn the consent behind a grant."""
    # Lists businesses across tenants, filtered by this partner's own grants.
    with system_scope(db):
        rows = partners.granted_businesses(db, partner)
        partners.record_access(
            db,
            partner,
            endpoint="list-businesses",
            path=request.url.path,
            status_code=status.HTTP_200_OK,
        )
        db.commit()
    return rows


@partner_router.get("/businesses/{business_id}/health-profile")
def health_profile(
    business_id: uuid.UUID,
    request: Request,
    start: date | None = None,
    end: date | None = None,
    partner: Partner = Depends(get_partner),
    db: Session = Depends(get_db),
) -> dict:
    """The Business Health Profile for one business, under the lending-assessment purpose."""
    # Step 1, system scope: look up this partner's grant. Filtered by partner and business.
    with system_scope(db):
        grant_row = partners.active_grant(db, business_id, partner.id, PROFILE_PURPOSE)
    details = {"partner_id": str(partner.id), "purpose": PROFILE_PURPOSE.value}
    if grant_row is None:
        raise AccessDenied(
            status.HTTP_403_FORBIDDEN,
            "This partner has no access to this business for this purpose",
            reason="not_granted",
            business_id=business_id,
            details=details,
        )

    # Step 2, the business's tenant: from here, row-level security limits every read to it.
    set_tenant(db, business_id)
    require_business_consent(db, business_id, PROFILE_PURPOSE, details=details)
    business = db.get(Business, business_id)
    if business is None:  # cannot happen with the grant's foreign key, but never guess
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Business not found")
    try:
        document = partners.health_profile(db, business, start, end)
    except PartnerError as exc:
        _refuse(db, exc)
    partners.record_access(
        db,
        partner,
        endpoint="health-profile",
        path=request.url.path,
        status_code=status.HTTP_200_OK,
        business_id=business_id,
        purpose=PROFILE_PURPOSE,
    )
    db.commit()
    return document
