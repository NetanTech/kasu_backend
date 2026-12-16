import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models.enums import SyncEntityType, SyncOpKind, SyncOpStatus
from app.schemas.common import ORM


class SyncOperationOut(ORM):
    id: uuid.UUID
    client_ref: str
    entity_type: SyncEntityType
    entity_id: uuid.UUID | None
    op: SyncOpKind
    status: SyncOpStatus
    base_version: int | None
    server_version: int | None
    payload: dict[str, Any] | None
    server_snapshot: dict[str, Any] | None
    resolution: dict[str, Any] | None
    notice: str | None
    actor_user_id: uuid.UUID | None
    created_at: datetime


class SyncResolveIn(BaseModel):
    action: Literal["keep_server", "apply_client"] = Field(
        description=(
            "keep_server leaves the ledger as-is; apply_client reapplies the offline "
            "payload (owner only)."
        )
    )
