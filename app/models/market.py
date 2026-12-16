"""Market prices: what a product sold for, as observed by a named source (PRD §14).

Each observation keeps the four attributes the PRD asks for: the source (who or what said it, and
how it was known), the location, the time it was observed, and a confidence set by the source
kind. Observations are never edited; a wrong one is voided with a reason (PRD §20).
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.base import CreatedAt, UUIDPk, str_enum
from app.models.enums import MarketSourceKind
from app.models.memory import Product


class MarketPrice(UUIDPk, CreatedAt, Base):
    __tablename__ = "market_prices"
    __table_args__ = (
        Index(
            "ix_market_prices_business_product_observed", "business_id", "product_id", "observed_at"
        ),
    )

    business_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))

    # Kobo per `unit`, as the source gave it. Kept in its own unit: "50kg bag" is not converted.
    price_minor: Mapped[int] = mapped_column(BigInteger)
    unit: Mapped[str] = mapped_column(String(60))
    location: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(200))
    source_kind: Mapped[MarketSourceKind] = mapped_column(str_enum(MarketSourceKind))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(Text)

    recorded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    voided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    void_reason: Mapped[str | None] = mapped_column(String(500))

    product: Mapped[Product] = relationship()
