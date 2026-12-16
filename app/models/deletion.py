"""Deletion receipts: a record that a business or account was deleted, how much was removed, and
who asked (PRD §31)."""

import uuid

from sqlalchemy import ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAt, UUIDPk


class DeletionReceipt(UUIDPk, CreatedAt, Base):
    """Survives the deletion it describes. `subject_id` has no foreign key on purpose: the row it
    points at is gone. It holds counts, not the deleted data."""

    __tablename__ = "deletion_receipts"

    subject: Mapped[str] = mapped_column(String(20))  # "business" | "user"
    subject_id: Mapped[uuid.UUID] = mapped_column(index=True)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    record_counts: Mapped[dict] = mapped_column(JSONB, default=dict)
