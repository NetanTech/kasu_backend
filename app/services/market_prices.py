"""Market prices (PRD §14): observed prices, each with its source, location, time and confidence.

KASU does not fetch prices from anywhere. A member records what a named source said, and the
record keeps where it came from. Every response is labelled as an observation at its `observed_at`
time, never as live. A price older than `STALE_AFTER_DAYS` is flagged stale, and its confidence
drops to low, so it can't look as current as a fresh one.
"""

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Business, MarketPrice, Product
from app.models.base import utcnow
from app.models.enums import MarketSourceKind
from app.services.analytics import Confidence
from app.services.memory import resolve_product
from app.services.normalization import from_minor, to_minor

STALE_AFTER_DAYS = 14
MAX_FUTURE = timedelta(days=1)

DISCLAIMER = (
    "Each price is as its source observed it at observed_at. KASU does not stream live prices, "
    "and a price is not current just because it is listed."
)

# How much each kind of source can be trusted (PRD §19). Thresholds are a later decision (D6);
# these are the defaults until then.
_KIND_CONFIDENCE: dict[MarketSourceKind, tuple[str, str]] = {
    MarketSourceKind.PUBLISHED: ("high", "Published by a named source."),
    MarketSourceKind.MARKET_SURVEY: (
        "medium",
        "Checked by someone in the market or with a supplier.",
    ),
    MarketSourceKind.REPORTED: ("low", "Passed on by someone and not checked."),
}


class MarketPriceError(Exception):
    pass


def record_price(
    db: Session,
    business: Business,
    user_id: uuid.UUID,
    *,
    product_id: uuid.UUID | None,
    product_name: str | None,
    product_is_new: bool,
    price: Decimal,
    unit: str,
    location: str,
    source: str,
    source_kind: MarketSourceKind,
    observed_at: datetime,
    note: str | None,
) -> MarketPrice:
    if observed_at.tzinfo is None:
        raise MarketPriceError(
            "observed_at needs a timezone, for example 2026-12-01T09:00:00+01:00"
        )
    if observed_at > utcnow() + MAX_FUTURE:
        raise MarketPriceError("A price can't be observed in the future")
    if price <= 0:
        raise MarketPriceError("The price must be more than zero")

    if product_id is not None:
        # Scoped to this business: another tenant's product id is simply unknown here.
        pid = db.scalar(
            select(Product.id).where(Product.id == product_id, Product.business_id == business.id)
        )
        if pid is None:
            raise MarketPriceError("Unknown product_id")
    else:
        res = resolve_product(db, business.id, product_name or "", force_new=product_is_new)
        if res.entity is None:
            raise MarketPriceError(res.issue or "Unknown product")
        pid = res.entity.id

    row = MarketPrice(
        business_id=business.id,
        product_id=pid,
        price_minor=to_minor(price),
        unit=unit.strip(),
        location=location.strip(),
        source=source.strip(),
        source_kind=source_kind,
        observed_at=observed_at,
        note=note,
        recorded_by=user_id,
    )
    db.add(row)
    db.flush()
    return row


def void_price(db: Session, row: MarketPrice, user_id: uuid.UUID, reason: str) -> MarketPrice:
    if row.voided_at is not None:
        raise MarketPriceError("This price is already voided")
    row.voided_at = utcnow()
    row.voided_by = user_id
    row.void_reason = reason.strip()
    db.flush()
    return row


def latest_prices(db: Session, business_id: uuid.UUID) -> list[MarketPrice]:
    """The newest non-voided observation for each product and location (case ignored)."""
    key = func.lower(MarketPrice.location)
    return list(
        db.scalars(
            select(MarketPrice)
            .where(MarketPrice.business_id == business_id, MarketPrice.voided_at.is_(None))
            .distinct(MarketPrice.product_id, key)
            .order_by(MarketPrice.product_id, key, MarketPrice.observed_at.desc())
        )
    )


def describe(
    db: Session, rows: list[MarketPrice], now: datetime | None = None
) -> list[dict[str, Any]]:
    """Each observation with its four attributes, its freshness and its confidence."""
    if not rows:
        return []
    now = now or utcnow()
    names = dict(
        db.execute(
            select(Product.id, Product.name).where(Product.id.in_({r.product_id for r in rows}))
        ).all()
    )
    out = []
    for r in rows:
        age_days = max(0, (now - r.observed_at).days)
        stale = age_days > STALE_AFTER_DAYS
        level, reason = _KIND_CONFIDENCE[r.source_kind]
        conf = Confidence(level=level, reasons=[reason])
        if stale:
            conf.lower(
                "low",
                f"Observed {age_days} days ago. Prices older than "
                f"{STALE_AFTER_DAYS} days are stale.",
            )
        out.append(
            {
                "id": r.id,
                "product_id": r.product_id,
                "product_name": names.get(r.product_id),
                "price": from_minor(r.price_minor),
                "unit": r.unit,
                "location": r.location,
                "source": r.source,
                "source_kind": r.source_kind,
                "observed_at": r.observed_at,
                "note": r.note,
                "basis": "known",
                "confidence": conf.as_dict(),
                "freshness": "stale" if stale else "fresh",
                "age_days": age_days,
                "voided_at": r.voided_at,
                "void_reason": r.void_reason,
            }
        )
    return out
