"""Sync status query and conflict resolution (PRD §7.4 / D7)."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.deps import BusinessContext, require
from app.core.db import get_db
from app.models.enums import Permission, SyncOpStatus
from app.schemas.sync import SyncOperationOut, SyncResolveIn
from app.services import sync as sync_service

router = APIRouter(prefix="/businesses/{business_id}/sync", tags=["sync"])


@router.get("", response_model=list[SyncOperationOut])
def list_sync(
    client_ref: list[str] | None = Query(
        default=None, description="Return ops for these client refs (repeat the param)."
    ),
    status_filter: SyncOpStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> list[SyncOperationOut]:
    """Sync state for queued client refs, or the conflict inbox (`status=needs_review`)."""
    rows = sync_service.list_operations(
        db, ctx.id, client_refs=client_ref, status=status_filter, limit=limit
    )
    return [SyncOperationOut.model_validate(r) for r in rows]


@router.get("/{operation_id}", response_model=SyncOperationOut)
def get_sync(
    operation_id: uuid.UUID,
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> SyncOperationOut:
    row = sync_service.get_operation(db, ctx.id, operation_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Sync operation not found")
    return SyncOperationOut.model_validate(row)


@router.post("/{operation_id}/resolve", response_model=SyncOperationOut)
def resolve_sync(
    operation_id: uuid.UUID,
    body: SyncResolveIn,
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> SyncOperationOut:
    row = sync_service.get_operation(db, ctx.id, operation_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Sync operation not found")
    if row.status != SyncOpStatus.NEEDS_REVIEW:
        raise HTTPException(status.HTTP_409_CONFLICT, "Only needs_review items can be resolved")
    try:
        sync_service.resolve(db, row, action=body.action, actor_user_id=ctx.user.id, role=ctx.role)
        db.commit()
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    db.refresh(row)
    return SyncOperationOut.model_validate(row)
