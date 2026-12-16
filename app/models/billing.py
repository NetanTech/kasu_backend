"""A business's plan and trial (PRD §29)."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAt, UUIDPk, str_enum
from app.models.enums import Plan


class Subscription(UUIDPk, CreatedAt, Base):
    """One row per business, created on first use. Free until a plan is set or a trial starts."""

    __tablename__ = "subscriptions"

    business_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), unique=True
    )
    plan: Mapped[Plan] = mapped_column(str_enum(Plan, 20), default=Plan.FREE)
    trial_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
