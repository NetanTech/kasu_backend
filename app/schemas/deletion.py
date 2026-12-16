import uuid

from pydantic import BaseModel, Field


class BusinessDeleteIn(BaseModel):
    confirm_name: str = Field(
        min_length=1,
        max_length=200,
        description="The business name, typed exactly, to confirm the deletion.",
    )


class UserDeleteIn(BaseModel):
    password: str = Field(min_length=1, max_length=200, description="Your current password.")


class DeletionOut(BaseModel):
    deleted: bool = True
    receipt_id: uuid.UUID
    record_counts: dict[str, int]
