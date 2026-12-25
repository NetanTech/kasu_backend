"""Deleting a business or an account (PRD §31).

* A business is deleted for real: its rows cascade in the database and its uploaded source files
  are removed from disk. A deletion receipt (counts, time, who asked) survives it.
* An account is anonymized, not removed. The row stays so that audit history still resolves to
  a person, but everything that identifies them is replaced. Memberships and notifications go.
"""

import secrets
import shutil
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.models import (
    AnalyticsEvent,
    AuditEvent,
    Business,
    BusinessMember,
    ConsentRecord,
    Counterparty,
    DeletionReceipt,
    ExpenseCategory,
    ImportBatch,
    ImportRow,
    Invitation,
    MarketPrice,
    Notification,
    PartnerGrant,
    Product,
    ProductAlias,
    ProductUnit,
    StockCount,
    Subscription,
    SyncOperation,
    Transaction,
    TransactionEvent,
    User,
    WeeklyBrief,
)
from app.models.enums import MemberRole

# Every table that holds rows for one business, counted for the receipt before the delete.
# access_denials and partner_access are deliberately absent: the security and access logs outlive
# the business (KASU-002).
_BUSINESS_COUNTS: tuple[tuple[str, Any], ...] = (
    ("transactions", Transaction),
    ("transaction_events", TransactionEvent),
    ("products", Product),
    ("product_units", ProductUnit),
    ("product_aliases", ProductAlias),
    ("counterparties", Counterparty),
    ("expense_categories", ExpenseCategory),
    ("stock_counts", StockCount),
    ("market_prices", MarketPrice),
    ("analytics_events", AnalyticsEvent),
    ("sync_operations", SyncOperation),
    ("import_batches", ImportBatch),
    ("import_rows", ImportRow),
    ("audit_events", AuditEvent),
    ("consent_records", ConsentRecord),
    ("subscriptions", Subscription),
    ("partner_grants", PartnerGrant),
    ("invitations", Invitation),
    ("members", BusinessMember),
    ("weekly_briefs", WeeklyBrief),
    ("notifications", Notification),
)


def owned_businesses(db: Session, user: User) -> list[Business]:
    """Businesses where this user is the owner. Ownership has to move before they can leave."""
    return list(
        db.scalars(
            select(Business)
            .join(BusinessMember, BusinessMember.business_id == Business.id)
            .where(BusinessMember.user_id == user.id, BusinessMember.role == MemberRole.OWNER)
            .order_by(Business.name)
        )
    )


def delete_business(db: Session, business: Business, actor: User) -> DeletionReceipt:
    """Stage the deletion. The caller commits, and then calls `remove_source_files`."""
    business_id = business.id
    counts = {
        name: db.scalar(
            select(func.count()).select_from(model).where(model.business_id == business_id)
        )
        for name, model in _BUSINESS_COUNTS
    }
    receipt = DeletionReceipt(
        subject="business",
        subject_id=business_id,
        requested_by=actor.id,
        record_counts=counts,
    )
    db.add(receipt)
    db.flush()
    # Core delete, so the database cascades (ON DELETE CASCADE) instead of the ORM clearing
    # the foreign keys of each child row first.
    db.execute(delete(Business).where(Business.id == business_id))
    return receipt


def remove_source_files(business_id) -> None:
    """Uploaded originals live in one folder per business. Remove it after the commit."""
    shutil.rmtree(get_settings().upload_dir / str(business_id), ignore_errors=True)


def delete_account(db: Session, user: User) -> DeletionReceipt:
    """Anonymize the account. The caller checks `owned_businesses` first and commits."""
    memberships = db.scalar(
        select(func.count()).select_from(BusinessMember).where(BusinessMember.user_id == user.id)
    )
    notifications = db.scalar(
        select(func.count()).select_from(Notification).where(Notification.user_id == user.id)
    )
    receipt = DeletionReceipt(
        subject="user",
        subject_id=user.id,
        requested_by=user.id,
        record_counts={"memberships": memberships, "notifications": notifications},
    )
    db.add(receipt)
    db.execute(delete(BusinessMember).where(BusinessMember.user_id == user.id))
    db.execute(delete(Notification).where(Notification.user_id == user.id))

    # The row stays, so the audit trail still points at a (now anonymous) person.
    user.email = f"deleted-{user.id}@deleted.invalid"
    user.full_name = "Deleted user"
    user.phone = None
    user.password_hash = hash_password(secrets.token_urlsafe(32))  # unusable: nobody knows it
    user.is_active = False
    return receipt
