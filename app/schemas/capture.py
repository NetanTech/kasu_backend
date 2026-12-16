from pydantic import BaseModel, Field


class TextCaptureIn(BaseModel):
    text: str = Field(
        min_length=1,
        max_length=500,
        description="One sentence, e.g. 'sold 5 bags rice 45k to Mama Ngozi'.",
    )


class DraftFieldOut(BaseModel):
    value: str | None
    confidence: float
    source: str | None = None


class TextDraftOut(BaseModel):
    """A draft transaction. Nothing has been saved: `committed` is always false. Send
    `transaction` to POST /transactions once the user has checked and confirmed it."""

    text: str
    committed: bool = False
    complete: bool = Field(description="False when a required field is missing.")
    fields: dict[str, DraftFieldOut]
    missing: list[str]
    flagged: list[str] = Field(description="Fields to check: low confidence, or missing.")
    transaction: dict[str, str]
