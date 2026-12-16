import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.models.enums import MarketSourceKind


class MarketPriceIn(BaseModel):
    product_id: uuid.UUID | None = None
    product_name: str | None = Field(default=None, min_length=1, max_length=200)
    product_is_new: bool = False
    price: Decimal = Field(gt=0, max_digits=18, decimal_places=2, description="Naira per unit")
    unit: str = Field(min_length=1, max_length=60, description='For example "50kg bag" or "kg"')
    location: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=200, description="Who or what gave the price")
    source_kind: MarketSourceKind
    observed_at: datetime = Field(description="When the source observed it, with a timezone")
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _one_product(self):
        if (self.product_id is None) == (self.product_name is None):
            raise ValueError("Give either product_id or product_name")
        return self


class ConfidenceOut(BaseModel):
    level: Literal["high", "medium", "low"]
    reasons: list[str]


class MarketPriceOut(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID
    product_name: str | None
    price: Decimal = Field(description="Naira per unit, as the source gave it")
    unit: str
    location: str
    source: str
    source_kind: MarketSourceKind
    observed_at: datetime
    note: str | None
    basis: Literal["known"]
    confidence: ConfidenceOut
    freshness: Literal["fresh", "stale"]
    age_days: int = Field(description="Days since observed_at")
    voided_at: datetime | None
    void_reason: str | None


class MarketPriceList(BaseModel):
    disclaimer: str
    prices: list[MarketPriceOut]


class VoidPriceIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
