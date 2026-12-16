"""Market prices (PRD §14): record what a named source observed, and read the prices with their
freshness. Any member can read; members who can record data can record and void."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import BusinessContext, get_business, require
from app.core.db import get_db
from app.models import MarketPrice
from app.models.enums import Permission
from app.schemas.market import MarketPriceIn, MarketPriceList, MarketPriceOut, VoidPriceIn
from app.services.market_prices import (
    DISCLAIMER,
    MarketPriceError,
    describe,
    latest_prices,
    record_price,
    void_price,
)

router = APIRouter(prefix="/businesses/{business_id}/market-prices", tags=["market prices"])


@router.post("", response_model=MarketPriceOut, status_code=status.HTTP_201_CREATED)
def create_price(
    body: MarketPriceIn,
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> dict:
    """Record a price a named source observed. The source, location and observation time are kept
    with it. Nothing is fetched from outside KASU."""
    try:
        row = record_price(
            db,
            ctx.business,
            ctx.user.id,
            product_id=body.product_id,
            product_name=body.product_name,
            product_is_new=body.product_is_new,
            price=body.price,
            unit=body.unit,
            location=body.location,
            source=body.source,
            source_kind=body.source_kind,
            observed_at=body.observed_at,
            note=body.note,
        )
        db.commit()
    except MarketPriceError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return describe(db, [row])[0]


@router.get("", response_model=MarketPriceList)
def list_prices(
    product_id: uuid.UUID | None = None,
    location: str | None = Query(default=None, max_length=200),
    include_voided: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    ctx: BusinessContext = Depends(get_business),
    db: Session = Depends(get_db),
) -> dict:
    """Recorded prices, newest observation first. `freshness` says whether each is stale."""
    stmt = select(MarketPrice).where(MarketPrice.business_id == ctx.id)
    if product_id:
        stmt = stmt.where(MarketPrice.product_id == product_id)
    if location:
        stmt = stmt.where(func.lower(MarketPrice.location) == location.strip().lower())
    if not include_voided:
        stmt = stmt.where(MarketPrice.voided_at.is_(None))
    rows = list(
        db.scalars(
            stmt.order_by(MarketPrice.observed_at.desc(), MarketPrice.created_at.desc()).limit(
                limit
            )
        )
    )
    return {"disclaimer": DISCLAIMER, "prices": describe(db, rows)}


@router.get("/latest", response_model=MarketPriceList)
def latest(
    ctx: BusinessContext = Depends(get_business),
    db: Session = Depends(get_db),
) -> dict:
    """The newest price for each product and location. Stale ones are still listed, flagged."""
    rows = sorted(latest_prices(db, ctx.id), key=lambda r: r.observed_at, reverse=True)
    return {"disclaimer": DISCLAIMER, "prices": describe(db, rows)}


@router.post("/{price_id}/void", response_model=MarketPriceOut)
def void(
    price_id: uuid.UUID,
    body: VoidPriceIn,
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> dict:
    """Retract a wrong price. It stays in history but leaves the current prices."""
    row = db.scalar(
        select(MarketPrice).where(MarketPrice.id == price_id, MarketPrice.business_id == ctx.id)
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Market price not found")
    try:
        void_price(db, row, ctx.user.id, body.reason)
        db.commit()
    except MarketPriceError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return describe(db, [row])[0]
