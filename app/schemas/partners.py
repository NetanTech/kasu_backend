import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.enums import ConsentPurpose


class GrantIn(BaseModel):
    partner_id: uuid.UUID
    purpose: ConsentPurpose


class GrantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    partner_id: uuid.UUID
    partner_name: str
    purpose: ConsentPurpose
    granted_by: uuid.UUID | None
    created_at: datetime
    revoked_at: datetime | None


class AccessOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    partner_id: uuid.UUID
    partner_name: str
    business_id: uuid.UUID | None
    purpose: ConsentPurpose | None
    endpoint: str
    status_code: int
    created_at: datetime


class PartnerBusinessOut(BaseModel):
    business_id: uuid.UUID
    business_name: str
    purpose: ConsentPurpose
    granted_at: datetime
    access_allowed: bool
