"""Data export (PRD §31): everything KASU holds for a business, or everything about a person, as
one documented JSON document. The format is described in the README ("Data export").

Password hashes and invitation token hashes are never exported: they are credentials, not data
about the person or the business.
"""

import base64
import hashlib
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import inspect, or_, select
from sqlalchemy.orm import Session

from app.models import (
    AccessDenial,
    AnalyticsEvent,
    AuditEvent,
    Business,
    BusinessMember,
    ConsentRecord,
    Counterparty,
    ExpenseCategory,
    ImportBatch,
    ImportRow,
    Invitation,
    MarketPrice,
    Notification,
    PartnerAccess,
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
from app.models.base import utcnow

BUSINESS_FORMAT = "kasu.business-export"
USER_FORMAT = "kasu.user-export"
FORMAT_VERSION = 1

NEVER_EXPORTED = frozenset({"password_hash", "token_hash"})

# Tables whose rows belong to one business and are exported as flat lists.
_BUSINESS_SCOPED: tuple[tuple[str, Any], ...] = (
    ("invitations", Invitation),
    ("audit_events", AuditEvent),
    ("products", Product),
    ("product_units", ProductUnit),
    ("product_aliases", ProductAlias),
    ("counterparties", Counterparty),
    ("expense_categories", ExpenseCategory),
    ("stock_counts", StockCount),
    ("market_prices", MarketPrice),
    ("analytics_events", AnalyticsEvent),
    ("sync_operations", SyncOperation),
    ("weekly_briefs", WeeklyBrief),
    ("notifications", Notification),
    ("access_denials", AccessDenial),
    ("consent_records", ConsentRecord),
    ("subscriptions", Subscription),
    ("partner_grants", PartnerGrant),
    ("partner_access", PartnerAccess),
)


def _row(obj: Any) -> dict[str, Any]:
    """Every column of a row, by name, minus credentials."""
    return {
        attr.key: getattr(obj, attr.key)
        for attr in inspect(type(obj)).column_attrs
        if attr.key not in NEVER_EXPORTED
    }


def _rows(db: Session, stmt) -> list[dict[str, Any]]:
    return [_row(obj) for obj in db.scalars(stmt)]


def _source_file(batch: ImportBatch) -> dict[str, Any]:
    """The original uploaded file, so every imported record still traces back to its source."""
    path = Path(batch.storage_path)
    if not path.is_file():
        return {"available": False}
    data = path.read_bytes()
    return {
        "available": True,
        "filename": batch.filename,
        "sha256": hashlib.sha256(data).hexdigest(),
        "content_base64": base64.b64encode(data).decode("ascii"),
    }


def business_export(db: Session, business: Business) -> dict[str, Any]:
    bid = business.id

    members = [
        {
            "user_id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "role": member.role,
            "joined_at": member.created_at,
        }
        for member, user in db.execute(
            select(BusinessMember, User)
            .join(User, User.id == BusinessMember.user_id)
            .where(BusinessMember.business_id == bid)
            .order_by(BusinessMember.created_at)
        )
    ]

    # Each transaction carries its full history: created, corrected, confirmed, voided.
    history: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for event in db.scalars(
        select(TransactionEvent)
        .where(TransactionEvent.business_id == bid)
        .order_by(TransactionEvent.created_at)
    ):
        history[event.transaction_id].append(_row(event))
    transactions = [
        {**_row(txn), "events": history.get(txn.id, [])}
        for txn in db.scalars(
            select(Transaction)
            .where(Transaction.business_id == bid)
            .order_by(Transaction.occurred_on, Transaction.created_at)
        )
    ]

    imports = []
    row_total = 0
    for batch in db.scalars(
        select(ImportBatch).where(ImportBatch.business_id == bid).order_by(ImportBatch.created_at)
    ):
        rows = _rows(
            db,
            select(ImportRow).where(ImportRow.batch_id == batch.id).order_by(ImportRow.row_number),
        )
        row_total += len(rows)
        # storage_path is this server's file layout, not data about the business.
        batch_row = {k: v for k, v in _row(batch).items() if k != "storage_path"}
        imports.append({**batch_row, "rows": rows, "source_file": _source_file(batch)})

    data: dict[str, Any] = {
        "format": BUSINESS_FORMAT,
        "format_version": FORMAT_VERSION,
        "exported_at": utcnow(),
        "business": _row(business),
        "members": members,
        "transactions": transactions,
        "imports": imports,
    }
    for name, model in _BUSINESS_SCOPED:
        order = getattr(model, "created_at", None) or getattr(model, "occurred_at", model.id)
        data[name] = _rows(db, select(model).where(model.business_id == bid).order_by(order))
    data["record_counts"] = {
        "members": len(members),
        "transactions": len(transactions),
        "transaction_events": sum(len(t["events"]) for t in transactions),
        "imports": len(imports),
        "import_rows": row_total,
        **{name: len(data[name]) for name, _ in _BUSINESS_SCOPED},
    }
    return data


def user_export(db: Session, user: User) -> dict[str, Any]:
    memberships = [
        {
            "business_id": business.id,
            "business_name": business.name,
            "role": member.role,
            "joined_at": member.created_at,
        }
        for member, business in db.execute(
            select(BusinessMember, Business)
            .join(Business, Business.id == BusinessMember.business_id)
            .where(BusinessMember.user_id == user.id)
            .order_by(BusinessMember.created_at)
        )
    ]
    return {
        "format": USER_FORMAT,
        "format_version": FORMAT_VERSION,
        "exported_at": utcnow(),
        "account": _row(user),
        "memberships": memberships,
        "notifications": _rows(
            db,
            select(Notification)
            .where(Notification.user_id == user.id)
            .order_by(Notification.created_at),
        ),
        "access_denials": _rows(
            db,
            select(AccessDenial)
            .where(AccessDenial.user_id == user.id)
            .order_by(AccessDenial.created_at),
        ),
        # Every consent decision you made: your own, and any you made as a business owner.
        "consent_records": _rows(
            db,
            select(ConsentRecord)
            .where(ConsentRecord.user_id == user.id)
            .order_by(ConsentRecord.created_at),
        ),
        "audit_events": _rows(
            db,
            select(AuditEvent)
            .where(or_(AuditEvent.actor_user_id == user.id, AuditEvent.target_user_id == user.id))
            .order_by(AuditEvent.created_at),
        ),
        "note": (
            "Sales, purchases and other records you entered belong to the business you recorded "
            "them for. They are in that business's export, not this one."
        ),
    }
