from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

QuestionStatus = Literal["answered", "not_enough_data"]
QuestionIntent = Literal[
    "performance",
    "sales",
    "profit",
    "expenses",
    "personal_use",
    "cash",
    "hire",
    "stock",
    "customers",
    "unsupported",
]


class QuestionIn(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    start: date | None = None
    end: date | None = None


class QuestionOut(BaseModel):
    question: str
    period: dict[str, date]
    status: QuestionStatus
    intent: QuestionIntent
    what_happened: str
    why: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    confidence: str | None = None
    what_to_do: str | None = None
    sources: list[str] = Field(default_factory=list)
