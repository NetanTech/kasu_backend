"""All writes to the ledger go through here so every change produces an audit event (PRD §20)."""

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import local_today
from app.models import Transaction, TransactionEvent
from app.models.base import utcnow
from app.models.enums import (
    LIVE_STATUSES,
    Settlement,
    TransactionEventType,
    TransactionKind,
    TransactionSource,
    TransactionStatus,
)
from app.services.normalization import normalize_key

# Fields a user may correct. Anything else (ids, source, version...) is system-owned.
CORRECTABLE_FIELDS = (
    "kind",
    "settlement",
    "occurred_on",
    "amount_minor",
    "quantity",
    "unit",
    "entered_quantity",
    "entered_unit",
    "product_id",
    "counterparty_id",
    "category",
    "description",
    "channel",
    "location",
    "occurred_time",
)

SNAPSHOT_FIELDS = (
    *CORRECTABLE_FIELDS,
    "status",
    "currency",
    "confidence",
    "source",
    "source_ref",
    "reverses_id",
    "replaces_id",
    "replaced_by_id",
)


class LedgerError(Exception):
    pass


@dataclass
class TransactionDraft:
    kind: TransactionKind
    occurred_on: date
    amount_minor: int
    source: TransactionSource
    settlement: Settlement = Settlement.PAID
    currency: str = "NGN"
    quantity: Decimal | None = None
    unit: str | None = None
    entered_quantity: Decimal | None = None
    entered_unit: str | None = None
    product_id: uuid.UUID | None = None
    counterparty_id: uuid.UUID | None = None
    category: str | None = None
    description: str | None = None
    channel: str | None = None
    location: str | None = None
    occurred_time: time | None = None
    source_ref: str | None = None
    client_ref: str | None = None
    confidence: float = 1.0
    status: TransactionStatus = TransactionStatus.CONFIRMED
    extra: dict[str, Any] = field(default_factory=dict)


def dedupe_key(
    kind: TransactionKind,
    occurred_on: date,
    amount_minor: int,
    product_id: uuid.UUID | None,
    description: str | None,
) -> str:
    basis = "|".join(
        [
            str(kind),
            occurred_on.isoformat(),
            str(amount_minor),
            str(product_id or ""),
            normalize_key(description or ""),
        ]
    )
    return hashlib.sha256(basis.encode()).hexdigest()


def _jsonable(value: Any) -> Any:
    if isinstance(value, uuid.UUID | date | Decimal | time):
        return str(value)
    return value


def snapshot(txn: Transaction) -> dict[str, Any]:
    return {f: _jsonable(getattr(txn, f)) for f in SNAPSHOT_FIELDS}


def _record_event(
    db: Session,
    txn: Transaction,
    event_type: TransactionEventType,
    actor: uuid.UUID | None,
    changes: dict[str, list[Any]] | None = None,
    reason: str | None = None,
) -> TransactionEvent:
    event = TransactionEvent(
        business_id=txn.business_id,
        transaction_id=txn.id,
        event_type=event_type,
        version=txn.version,
        snapshot=snapshot(txn),
        changes=changes,
        reason=reason,
        actor_user_id=actor,
    )
    db.add(event)
    return event


def live_transaction(db: Session, txn: Transaction) -> Transaction:
    """Follow a correction chain to the row that currently counts."""
    seen: set[uuid.UUID] = set()
    while txn.status == TransactionStatus.REVERSED and txn.replaced_by_id:
        if txn.id in seen:
            break
        seen.add(txn.id)
        nxt = db.get(Transaction, txn.replaced_by_id)
        if nxt is None:
            break
        txn = nxt
    return txn


def find_existing_by_client_ref(
    db: Session, business_id: uuid.UUID, client_ref: str
) -> Transaction | None:
    found = db.scalar(
        select(Transaction).where(
            Transaction.business_id == business_id, Transaction.client_ref == client_ref
        )
    )
    return live_transaction(db, found) if found else None


def find_duplicates(
    db: Session, business_id: uuid.UUID, key: str, exclude_id: uuid.UUID | None = None
) -> list[Transaction]:
    stmt = select(Transaction).where(
        Transaction.business_id == business_id,
        Transaction.dedupe_key == key,
        Transaction.status.in_(LIVE_STATUSES),
    )
    if exclude_id:
        live = db.get(Transaction, exclude_id)
        if live is not None:
            exclude_id = live_transaction(db, live).id
        stmt = stmt.where(Transaction.id != exclude_id)
    return list(db.scalars(stmt))


def create_transaction(
    db: Session, business_id: uuid.UUID, draft: TransactionDraft, actor: uuid.UUID | None
) -> Transaction:
    if draft.amount_minor <= 0:
        raise LedgerError("Amount must be greater than zero")
    if draft.occurred_on > local_today() + timedelta(days=1):
        raise LedgerError("Transaction date cannot be in the future")

    txn = Transaction(
        id=uuid.uuid4(),
        business_id=business_id,
        kind=draft.kind,
        status=draft.status,
        settlement=draft.settlement,
        occurred_on=draft.occurred_on,
        amount_minor=draft.amount_minor,
        currency=draft.currency,
        quantity=draft.quantity,
        unit=draft.unit,
        entered_quantity=draft.entered_quantity,
        entered_unit=draft.entered_unit,
        product_id=draft.product_id,
        counterparty_id=draft.counterparty_id,
        category=draft.category,
        description=draft.description,
        channel=draft.channel,
        location=draft.location,
        occurred_time=draft.occurred_time,
        source=draft.source,
        source_ref=draft.source_ref,
        client_ref=draft.client_ref,
        confidence=draft.confidence,
        dedupe_key=dedupe_key(
            draft.kind, draft.occurred_on, draft.amount_minor, draft.product_id, draft.description
        ),
        version=1,
        created_by=actor,
    )
    db.add(txn)
    db.flush()
    _record_event(db, txn, TransactionEventType.CREATED, actor)
    if txn.status == TransactionStatus.CONFIRMED:
        from app.services.product_metrics import emit_recorded

        emit_recorded(
            db,
            txn.business_id,
            user_id=actor,
            source=txn.source.value if txn.source else None,
            properties={"transaction_id": str(txn.id)},
        )
    return txn


def _clone(
    source: Transaction,
    *,
    status: TransactionStatus,
    version: int,
    actor: uuid.UUID | None,
    reverses_id: uuid.UUID | None = None,
    replaces_id: uuid.UUID | None = None,
) -> Transaction:
    return Transaction(
        id=uuid.uuid4(),
        business_id=source.business_id,
        kind=source.kind,
        status=status,
        settlement=source.settlement,
        occurred_on=source.occurred_on,
        amount_minor=source.amount_minor,
        currency=source.currency,
        quantity=source.quantity,
        unit=source.unit,
        entered_quantity=source.entered_quantity,
        entered_unit=source.entered_unit,
        product_id=source.product_id,
        counterparty_id=source.counterparty_id,
        category=source.category,
        description=source.description,
        channel=source.channel,
        location=source.location,
        occurred_time=source.occurred_time,
        source=source.source,
        source_ref=source.source_ref,
        client_ref=None,
        confidence=source.confidence,
        dedupe_key=source.dedupe_key,
        version=version,
        created_by=actor,
        reverses_id=reverses_id,
        replaces_id=replaces_id,
    )


def correct_transaction(
    db: Session,
    txn: Transaction,
    updates: dict[str, Any],
    actor: uuid.UUID | None,
    reason: str | None = None,
) -> Transaction:
    """Cancel the live row with a reversing entry and append the corrected replacement.

    The original amounts are left as recorded. Readers follow `replaced_by_id` to the live row.
    """
    txn = live_transaction(db, txn)
    if txn.status == TransactionStatus.VOIDED:
        raise LedgerError("A voided transaction cannot be corrected")
    if txn.status == TransactionStatus.REVERSAL:
        raise LedgerError("A reversing entry cannot be corrected")
    if txn.status not in LIVE_STATUSES:
        raise LedgerError("Only a live transaction can be corrected")
    unknown = set(updates) - set(CORRECTABLE_FIELDS)
    if unknown:
        raise LedgerError(f"Fields cannot be corrected: {', '.join(sorted(unknown))}")
    if "amount_minor" in updates and updates["amount_minor"] <= 0:
        raise LedgerError("Amount must be greater than zero")
    if "occurred_on" in updates and updates["occurred_on"] > local_today() + timedelta(days=1):
        raise LedgerError("Transaction date cannot be in the future")

    changes: dict[str, list[Any]] = {}
    for name, new in updates.items():
        old = getattr(txn, name)
        if old != new:
            changes[name] = [_jsonable(old), _jsonable(new)]
    if not changes:
        return txn

    next_version = txn.version + 1
    reversal = _clone(
        txn,
        status=TransactionStatus.REVERSAL,
        version=1,
        actor=actor,
        reverses_id=txn.id,
    )
    replacement = _clone(
        txn,
        status=txn.status,
        version=next_version,
        actor=actor,
        replaces_id=txn.id,
    )
    for name, new in updates.items():
        setattr(replacement, name, new)
    replacement.dedupe_key = dedupe_key(
        replacement.kind,
        replacement.occurred_on,
        replacement.amount_minor,
        replacement.product_id,
        replacement.description,
    )
    # A human correcting a record is the strongest signal we have.
    replacement.confidence = 1.0

    db.add(reversal)
    db.add(replacement)
    db.flush()

    # Pointers only. The recorded amounts on the old row stay as they were.
    txn.status = TransactionStatus.REVERSED
    txn.replaced_by_id = replacement.id
    txn.version = next_version
    txn.updated_at = utcnow()
    _record_event(db, txn, TransactionEventType.CORRECTED, actor, changes, reason)
    _record_event(db, reversal, TransactionEventType.CREATED, actor)
    _record_event(db, replacement, TransactionEventType.CREATED, actor, reason=reason)
    return replacement


def confirm_transaction(db: Session, txn: Transaction, actor: uuid.UUID | None) -> Transaction:
    txn = live_transaction(db, txn)
    if txn.status != TransactionStatus.PROVISIONAL:
        raise LedgerError("Only provisional transactions can be confirmed")
    txn.status = TransactionStatus.CONFIRMED
    txn.confidence = 1.0
    txn.version += 1
    txn.updated_at = utcnow()
    _record_event(
        db,
        txn,
        TransactionEventType.CONFIRMED,
        actor,
        {"status": [TransactionStatus.PROVISIONAL.value, TransactionStatus.CONFIRMED.value]},
    )
    from app.services.product_metrics import emit_recorded

    emit_recorded(
        db,
        txn.business_id,
        user_id=actor,
        source="confirm",
        properties={"transaction_id": str(txn.id)},
    )
    return txn


def void_transaction(
    db: Session, txn: Transaction, actor: uuid.UUID | None, reason: str | None = None
) -> Transaction:
    txn = live_transaction(db, txn)
    if txn.status == TransactionStatus.REVERSAL:
        raise LedgerError("A reversing entry cannot be voided")
    if txn.status == TransactionStatus.VOIDED:
        raise LedgerError("Transaction is already voided")
    old = txn.status
    txn.status = TransactionStatus.VOIDED
    txn.version += 1
    txn.updated_at = utcnow()
    _record_event(
        db,
        txn,
        TransactionEventType.VOIDED,
        actor,
        {"status": [old.value, TransactionStatus.VOIDED.value]},
        reason,
    )
    return txn


def correction_history(db: Session, txn: Transaction) -> list[TransactionEvent]:
    """Created, corrected, confirmed and voided events for one logical record.

    Reversing entries stay on their own rows. The public history follows the correction chain
    so a reader who kept the first id still sees every correction.
    """
    if txn.reverses_id:
        original = db.get(Transaction, txn.reverses_id)
        if original is not None:
            txn = original
    root = txn
    seen: set[uuid.UUID] = set()
    while root.replaces_id and root.id not in seen:
        seen.add(root.id)
        parent = db.get(Transaction, root.replaces_id)
        if parent is None:
            break
        root = parent

    ids: list[uuid.UUID] = []
    cursor: Transaction | None = root
    seen.clear()
    while cursor is not None and cursor.id not in seen:
        seen.add(cursor.id)
        ids.append(cursor.id)
        cursor = db.get(Transaction, cursor.replaced_by_id) if cursor.replaced_by_id else None

    events = list(
        db.scalars(
            select(TransactionEvent)
            .where(TransactionEvent.transaction_id.in_(ids))
            .order_by(TransactionEvent.created_at, TransactionEvent.version)
        )
    )
    kept: list[TransactionEvent] = []
    for event in events:
        created_on_root = (
            event.transaction_id == root.id and event.event_type == TransactionEventType.CREATED
        )
        if created_on_root or event.event_type != TransactionEventType.CREATED:
            kept.append(event)
    return kept

