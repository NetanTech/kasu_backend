"""Offline sync status and D7 conflict handling (PRD §7.4).

A correction appends a reversing entry and a replacement; the original amounts stay as recorded.
Conflicts on material fields are not applied silently: they become `needs_review` unless the
actor is the owner, who wins and is logged. Both sides of every conflict are stored for restore.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import SyncOperation, Transaction
from app.models.enums import MemberRole, SyncEntityType, SyncOpKind, SyncOpStatus
from app.services.ledger import _jsonable, snapshot

# Fields that must never silently overwrite on a version conflict (D7).
MATERIAL_FIELDS = frozenset(
    {
        "amount_minor",
        "amount",
        "settlement",
        "kind",
        "occurred_on",
        "product_id",
        "quantity",
        "unit",
        "entered_quantity",
        "entered_unit",
        "counterparty_id",
    }
)


class SyncConflict(Exception):
    """Raised when a write is held for review. Carries the sync operation id."""

    def __init__(self, operation: SyncOperation):
        self.operation = operation
        super().__init__(operation.notice or "Sync conflict needs review")


def _payload(updates: dict[str, Any], reason: str | None) -> dict[str, Any]:
    return {"updates": {k: _jsonable(v) for k, v in updates.items()}, "reason": reason}


def record(
    db: Session,
    *,
    business_id: uuid.UUID,
    client_ref: str,
    entity_type: SyncEntityType,
    op: SyncOpKind,
    status: SyncOpStatus,
    actor_user_id: uuid.UUID | None,
    entity_id: uuid.UUID | None = None,
    base_version: int | None = None,
    server_version: int | None = None,
    payload: dict[str, Any] | None = None,
    server_snapshot: dict[str, Any] | None = None,
    notice: str | None = None,
    resolution: dict[str, Any] | None = None,
) -> SyncOperation:
    row = SyncOperation(
        business_id=business_id,
        client_ref=client_ref,
        entity_type=entity_type,
        entity_id=entity_id,
        op=op,
        status=status,
        base_version=base_version,
        server_version=server_version,
        payload=payload,
        server_snapshot=server_snapshot,
        notice=notice,
        resolution=resolution,
        actor_user_id=actor_user_id,
    )
    db.add(row)
    db.flush()
    return row


def _touches_material(updates: dict[str, Any]) -> bool:
    return bool(MATERIAL_FIELDS & updates.keys())


def apply_correct_with_sync(
    db: Session,
    txn: Transaction,
    updates: dict[str, Any],
    *,
    actor_user_id: uuid.UUID,
    role: MemberRole,
    client_ref: str | None,
    base_version: int | None,
    reason: str | None,
) -> tuple[Transaction, SyncOperation | None]:
    """Apply a correction, recording sync state when the client sent a ref or base version.

    Returns (txn, sync_op). Raises SyncConflict when the write is held for review.
    """
    from app.services import ledger

    sync_op: SyncOperation | None = None
    conflicted = base_version is not None and base_version != txn.version

    if conflicted:
        server_snap = snapshot(txn)
        material = _touches_material(updates)
        owner_wins = role == MemberRole.OWNER

        if material and not owner_wins:
            notice = (
                f"This change touches amounts or debt fields, but the record changed on the "
                f"server (you had version {base_version}, server is {txn.version}). It was not "
                f"applied. Review both versions and restore if needed."
            )
            sync_op = record(
                db,
                business_id=txn.business_id,
                client_ref=client_ref or f"conflict:{txn.id}:{txn.version}",
                entity_type=SyncEntityType.TRANSACTION,
                entity_id=txn.id,
                op=SyncOpKind.CORRECT,
                status=SyncOpStatus.NEEDS_REVIEW,
                actor_user_id=actor_user_id,
                base_version=base_version,
                server_version=txn.version,
                payload=_payload(updates, reason),
                server_snapshot=server_snap,
                notice=notice,
            )
            raise SyncConflict(sync_op)

        if material and owner_wins:
            notice = (
                f"Owner change applied over a concurrent edit (client version {base_version}, "
                f"server was {txn.version}). Both versions are logged."
            )
        else:
            notice = (
                f"Non-material fields updated after a concurrent edit (client version "
                f"{base_version}, server was {txn.version}). Last writer wins."
            )

        txn = ledger.correct_transaction(db, txn, updates, actor_user_id, reason)
        sync_op = record(
            db,
            business_id=txn.business_id,
            client_ref=client_ref or f"correct:{txn.id}:{txn.version}",
            entity_type=SyncEntityType.TRANSACTION,
            entity_id=txn.id,
            op=SyncOpKind.CORRECT,
            status=SyncOpStatus.ACCEPTED,
            actor_user_id=actor_user_id,
            base_version=base_version,
            server_version=txn.version,
            payload=_payload(updates, reason),
            server_snapshot=server_snap,
            notice=notice,
            resolution={
                "outcome": "owner_won" if owner_wins and material else "last_writer_wins",
                "applied": True,
            },
        )
        return txn, sync_op

    txn = ledger.correct_transaction(db, txn, updates, actor_user_id, reason)
    if client_ref:
        sync_op = record(
            db,
            business_id=txn.business_id,
            client_ref=client_ref,
            entity_type=SyncEntityType.TRANSACTION,
            entity_id=txn.id,
            op=SyncOpKind.CORRECT,
            status=SyncOpStatus.ACCEPTED,
            actor_user_id=actor_user_id,
            base_version=base_version,
            server_version=txn.version,
            payload=_payload(updates, reason),
            notice="Correction accepted.",
        )
    return txn, sync_op


def record_create(
    db: Session,
    txn: Transaction,
    *,
    client_ref: str,
    actor_user_id: uuid.UUID | None,
) -> SyncOperation:
    return record(
        db,
        business_id=txn.business_id,
        client_ref=client_ref,
        entity_type=SyncEntityType.TRANSACTION,
        entity_id=txn.id,
        op=SyncOpKind.CREATE,
        status=SyncOpStatus.ACCEPTED,
        actor_user_id=actor_user_id,
        server_version=txn.version,
        notice="Create accepted.",
    )


def list_operations(
    db: Session,
    business_id: uuid.UUID,
    *,
    client_refs: list[str] | None = None,
    status: SyncOpStatus | None = None,
    limit: int = 100,
) -> list[SyncOperation]:
    stmt = select(SyncOperation).where(SyncOperation.business_id == business_id)
    if client_refs:
        stmt = stmt.where(SyncOperation.client_ref.in_(client_refs))
    if status is not None:
        stmt = stmt.where(SyncOperation.status == status)
    stmt = stmt.order_by(SyncOperation.created_at.desc()).limit(limit)
    return list(db.scalars(stmt))


def get_operation(
    db: Session, business_id: uuid.UUID, operation_id: uuid.UUID
) -> SyncOperation | None:
    return db.scalar(
        select(SyncOperation).where(
            SyncOperation.id == operation_id, SyncOperation.business_id == business_id
        )
    )


def resolve(
    db: Session,
    op: SyncOperation,
    *,
    action: str,
    actor_user_id: uuid.UUID,
    role: MemberRole,
) -> SyncOperation:
    """Resolve a needs_review item: keep_server, or apply_client (owner only for material)."""
    if op.status != SyncOpStatus.NEEDS_REVIEW:
        raise SyncConflict(op)  # reuse type; caller maps message

    if action == "keep_server":
        op.status = SyncOpStatus.RESOLVED
        op.resolution = {"action": "keep_server", "by": str(actor_user_id)}
        op.notice = (op.notice or "") + " Resolved: kept the server version."
        return op

    if action != "apply_client":
        raise ValueError("action must be keep_server or apply_client")

    if role != MemberRole.OWNER:
        raise PermissionError("Only the owner can apply the client version on a conflict")

    if op.entity_type != SyncEntityType.TRANSACTION or op.entity_id is None:
        raise ValueError("Only transaction conflicts can be applied this way")

    from app.services import ledger

    txn = db.get(Transaction, op.entity_id)
    if txn is None:
        raise ValueError("Transaction no longer exists")
    txn = ledger.live_transaction(db, txn)

    payload = (op.payload or {}).get("updates") or {}
    # Drop non-ledger keys
    updates = {k: v for k, v in payload.items() if k in ledger.CORRECTABLE_FIELDS}
    reason = (op.payload or {}).get("reason")
    live = ledger.correct_transaction(db, txn, updates, actor_user_id, reason)
    op.status = SyncOpStatus.RESOLVED
    op.resolution = {
        "action": "apply_client",
        "by": str(actor_user_id),
        "server_version_after": live.version,
    }
    op.notice = (
        op.notice or ""
    ) + " Resolved: owner applied the offline client version. Both versions remain logged."
    op.server_version = live.version
    return op
