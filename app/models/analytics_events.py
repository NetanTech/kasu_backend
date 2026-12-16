"""Product analytics events (PRD §30). Append-only; never edited."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import UUIDPk, str_enum, utcnow
from app.models.enums import AnalyticsEventName


class AnalyticsEvent(UUIDPk, Base):
    __tablename__ = "analytics_events"
    __table_args__ = (
        Index("ix_analytics_events_business_event", "business_id", "event"),
        Index("ix_analytics_events_occurred_at", "occurred_at"),
    )

    business_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    event: Mapped[AnalyticsEventName] = mapped_column(str_enum(AnalyticsEventName))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    properties: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Optional free-form note for operators reading raw rows; not required by the report.
    source: Mapped[str | None] = mapped_column(String(100))
