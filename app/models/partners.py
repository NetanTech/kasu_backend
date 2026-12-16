"""Institutional partners and consent-based access (PRD §29.1).

A partner (a bank, a microfinance institution, a software platform) reads a business's data only
through a grant: the business owner grants the partner one purpose, and only while the business
has consented to that purpose (see app/services/consent.py). Every refused and every successful
access is recorded.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAt, UUIDPk, str_enum
from app.models.enums import ConsentPurpose


class Partner(UUIDPk, CreatedAt, Base):
    """An organisation with API access. Partners are created by an operator, not self-service."""

    __tablename__ = "partners"

    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))  # institution | software
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | suspended


class PartnerApiKey(UUIDPk, CreatedAt, Base):
    """A partner's key. Only its SHA-256 is stored; the key itself is shown once, at creation."""

    __tablename__ = "partner_api_keys"

    partner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("partners.id", ondelete="CASCADE"), index=True
    )
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(16))  # first characters, to tell keys apart
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PartnerGrant(UUIDPk, CreatedAt, Base):
    """The business allows this partner to use its data for one purpose. Revoking sets
    `revoked_at`; a partner has at most one active grant per purpose."""

    __tablename__ = "partner_grants"
    __table_args__ = (
        Index(
            "uq_partner_grants_active",
            "business_id",
            "partner_id",
            "purpose",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    business_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    partner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("partners.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[ConsentPurpose] = mapped_column(str_enum(ConsentPurpose, 40))
    granted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class PartnerAccess(UUIDPk, CreatedAt, Base):
    """Every successful partner read. `business_id` is null for listings that span businesses.

    No foreign key on business_id, on purpose: like the security log (KASU-002), the record of
    who read what must survive the business being deleted.
    """

    __tablename__ = "partner_access"
    __table_args__ = (Index("ix_partner_access_business_created", "business_id", "created_at"),)

    partner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("partners.id"), index=True)
    business_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    purpose: Mapped[ConsentPurpose | None] = mapped_column(str_enum(ConsentPurpose, 40))
    endpoint: Mapped[str] = mapped_column(String(64))
    path: Mapped[str] = mapped_column(String(500))
    status_code: Mapped[int] = mapped_column(Integer)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
