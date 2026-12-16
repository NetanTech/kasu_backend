import uuid
from datetime import datetime

from pydantic import BaseModel

from app.models.enums import ConsentPurpose


class ConsentIn(BaseModel):
    granted: bool


class ConsentOut(BaseModel):
    """The current decision for one purpose. `granted` is False, and the rest null, if the
    purpose has never been decided."""

    purpose: ConsentPurpose
    granted: bool
    policy_version: str | None
    changed_at: datetime | None
    decided_by: uuid.UUID | None


class ConsentHistoryOut(BaseModel):
    id: uuid.UUID
    purpose: ConsentPurpose
    granted: bool
    policy_version: str
    decided_by: uuid.UUID
    created_at: datetime


class ConsentStateOut(BaseModel):
    purposes: list[ConsentOut]
    history: list[ConsentHistoryOut]
