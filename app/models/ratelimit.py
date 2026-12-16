"""Rate-limit counters (PRD §31-32). One row per limited thing per fixed time window."""

from datetime import datetime

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class RateLimitHit(Base):
    """`key` is a SHA-256 of the bucket and the limited value (an email, an IP, a user id), so
    neither is stored in plain text."""

    __tablename__ = "rate_limit_hits"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
