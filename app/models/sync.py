"""Offline sync operations and conflict log (PRD §7.4 / D7). Append-only."""

import uuid
from typing import Any

from sqlalchemy import ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAt, UUIDPk, str_enum
from app.models.enums import SyncEntityType, SyncOpKind, SyncOpStatus


class SyncOperation(UUIDPk, CreatedAt, Base):
    __tablename__ = "sync_operations"
    __table_args__ = (
        Index("ix_sync_operations_business_client_ref", "business_id", "client_ref"),
        Index("ix_sync_operations_business_status", "business_id", "status"),
    )

    business_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    client_ref: Mapped[str] = mapped_column(String(200))
    entity_type: Mapped[SyncEntityType] = mapped_column(str_enum(SyncEntityType))
    entity_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    op: Mapped[SyncOpKind] = mapped_column(str_enum(SyncOpKind))
    status: Mapped[SyncOpStatus] = mapped_column(str_enum(SyncOpStatus))
    base_version: Mapped[int | None] = mapped_column(Integer)
    server_version: Mapped[int | None] = mapped_column(Integer)
    # What the client sent, and what the server held at conflict time.
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    server_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    resolution: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    notice: Mapped[str | None] = mapped_column(Text)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
