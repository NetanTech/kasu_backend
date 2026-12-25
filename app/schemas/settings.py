import uuid

from pydantic import BaseModel, Field

from app.models.enums import ExpenseCategoryGroup


class ExpenseCategoryOut(BaseModel):
    id: uuid.UUID | None
    slug: str
    name: str
    group: ExpenseCategoryGroup
    built_in: bool
    in_use: bool


class ExpenseCategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    group: ExpenseCategoryGroup


class AlertSettingsOut(BaseModel):
    low_stock_days: int
    spending_increase_pct: int
    personal_use_pct: int


class AlertSettingsUpdate(BaseModel):
    low_stock_days: int = Field(ge=1, le=90)
    spending_increase_pct: int = Field(ge=1, le=500)
    personal_use_pct: int = Field(ge=1, le=100)
