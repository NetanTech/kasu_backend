import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field, computed_field

from app.models.enums import (
    Settlement,
    TransactionEventType,
    TransactionKind,
    TransactionSource,
    TransactionStatus,
)
from app.schemas.common import ORM, Money
from app.services.normalization import from_minor


class TransactionCreate(BaseModel):
    kind: TransactionKind
    occurred_on: date
    amount: Money
    settlement: Settlement = Settlement.PAID
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    unit: str | None = Field(default=None, max_length=50)
    product_id: uuid.UUID | None = None
    product_name: str | None = Field(default=None, max_length=200)
    product_is_new: bool = False
    counterparty_name: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    channel: str | None = Field(
        default=None, max_length=100, description="How the sale happened, e.g. walk-in, WhatsApp."
    )
    location: str | None = Field(default=None, max_length=100)
    occurred_time: time | None = Field(default=None, description="Time of day, e.g. 14:30.")
    client_ref: str | None = Field(
        default=None,
        max_length=200,
        description="Client-generated id. Re-sending the same client_ref returns the original "
        "transaction instead of creating a duplicate (offline sync).",
    )


class TransactionCorrect(BaseModel):
    kind: TransactionKind | None = None
    occurred_on: date | None = None
    amount: Money | None = None
    settlement: Settlement | None = None
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    unit: str | None = Field(default=None, max_length=50)
    product_id: uuid.UUID | None = None
    category: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    channel: str | None = Field(default=None, max_length=100)
    location: str | None = Field(default=None, max_length=100)
    occurred_time: time | None = None
    reason: str | None = Field(default=None, max_length=500)
    # Offline sync (PRD §7.4 / D7): client_ref queues the op; base_version detects conflicts.
    client_ref: str | None = Field(default=None, max_length=200)
    base_version: int | None = Field(
        default=None, ge=1, description="Server version the client last saw."
    )


class VoidIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class TransactionOut(ORM):
    id: uuid.UUID
    kind: TransactionKind
    status: TransactionStatus
    settlement: Settlement
    occurred_on: date
    amount_minor: int
    currency: str
    # quantity/unit are in the product's canonical unit; entered_* is what was typed, if converted.
    quantity: Decimal | None
    unit: str | None
    entered_quantity: Decimal | None = None
    entered_unit: str | None = None
    product_id: uuid.UUID | None
    product_name: str | None = None
    counterparty_id: uuid.UUID | None
    counterparty_name: str | None = None
    category: str | None
    description: str | None
    channel: str | None
    location: str | None
    occurred_time: time | None
    source: TransactionSource
    source_ref: str | None
    client_ref: str | None
    confidence: float
    version: int
    created_at: datetime
    updated_at: datetime
    reverses_id: uuid.UUID | None = None
    replaces_id: uuid.UUID | None = None
    replaced_by_id: uuid.UUID | None = None

    @computed_field
    @property
    def amount(self) -> Decimal:
        return from_minor(self.amount_minor)


class TransactionPage(BaseModel):
    items: list[TransactionOut]
    total: int
    limit: int
    offset: int


class TransactionEventOut(ORM):
    id: uuid.UUID
    event_type: TransactionEventType
    version: int
    snapshot: dict[str, Any]
    changes: dict[str, Any] | None
    reason: str | None
    actor_user_id: uuid.UUID | None
    created_at: datetime
