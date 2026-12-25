import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from app.models.enums import MemberRole
from app.schemas.common import ORM


class BusinessCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    sector: str | None = Field(default=None, max_length=100)
    country: str = Field(default="NG", min_length=2, max_length=2)
    currency: str = Field(default="NGN", min_length=3, max_length=3)
    opening_cash: Decimal | None = Field(
        default=None, ge=0, max_digits=16, decimal_places=2, description="Cash on hand, in naira"
    )
    opening_cash_as_of: date | None = Field(
        default=None, description="Opening cash applies from the start of this day"
    )


class BusinessUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    sector: str | None = Field(default=None, max_length=100)
    opening_cash: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=2)
    opening_cash_as_of: date | None = None


class BusinessOut(ORM):
    id: uuid.UUID
    name: str
    sector: str | None
    country: str
    currency: str
    created_at: datetime
    opening_cash: Decimal
    opening_cash_as_of: date | None
    role: MemberRole


class ProductOut(ORM):
    id: uuid.UUID
    name: str
    unit: str | None  # canonical unit: quantities are stored in this unit
    category: str | None


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    unit: str | None = Field(default=None, max_length=50)
    category: str | None = Field(default=None, max_length=100)


class ProductUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    unit: str | None = Field(default=None, max_length=50)
    category: str | None = Field(default=None, max_length=100)


class AliasIn(BaseModel):
    alias: str = Field(min_length=1, max_length=200)


class ProductUnitIn(BaseModel):
    """'1 {unit} = {size} {size_unit}', e.g. 1 bag = 50 kg."""

    unit: str = Field(min_length=1, max_length=50, description="The pack, e.g. bag.")
    size: Decimal = Field(gt=0, max_digits=18, decimal_places=6)
    size_unit: str = Field(min_length=1, max_length=50, description="What the pack holds, e.g. kg.")


class ProductUnitOut(BaseModel):
    unit: str
    base_quantity: Decimal  # 1 {unit} = base_quantity {base_unit}


class ProductUnitsOut(BaseModel):
    base_unit: str | None  # the canonical unit quantities are stored in
    units: list[ProductUnitOut]
