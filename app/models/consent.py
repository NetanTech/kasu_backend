"""Consent decisions (PRD §31). Append-only: a change is a new row, never an edit."""

import uuid

from sqlalchemy import Boolean, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAt, UUIDPk, str_enum
from app.models.enums import ConsentPurpose


class ConsentRecord(UUIDPk, CreatedAt, Base):
    """One decision: granted (`granted=True`) or withdrawn. The current state of a purpose is its
    latest record.

    * A person's consent has no `business_id`, and `user_id` is that person.
    * A business's consent has `business_id`, and `user_id` is the owner who decided it.

    Rows are not updated or deleted by the app. A business's consents go with the business
    (cascade); a person's stay, because the account is anonymized, not removed.
    """

    __tablename__ = "consent_records"
    __table_args__ = (
        Index("ix_consent_records_subject_purpose", "user_id", "business_id", "purpose"),
        Index("ix_consent_records_business_purpose", "business_id", "purpose", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[ConsentPurpose] = mapped_column(str_enum(ConsentPurpose, 40))
    granted: Mapped[bool] = mapped_column(Boolean)
    policy_version: Mapped[str] = mapped_column(String(20))
