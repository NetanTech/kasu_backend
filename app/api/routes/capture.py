"""Text capture (PRD §7.4): one typed sentence in, a draft transaction out. Nothing is saved."""

from datetime import datetime
from enum import Enum
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import BusinessContext, require
from app.core.config import get_settings
from app.core.db import get_db
from app.models.enums import Permission
from app.schemas.capture import DraftFieldOut, TextCaptureIn, TextDraftOut
from app.services.capture_text import FieldGuess, TextDraft, parse_sentence
from app.services.memory import resolve_product

router = APIRouter(prefix="/businesses/{business_id}/capture", tags=["capture"])


def _field(guess: FieldGuess) -> DraftFieldOut:
    value = guess.value
    if value is None:
        text = None
    elif isinstance(value, Enum):
        text = str(value.value)
    else:
        text = str(value)
    return DraftFieldOut(value=text, confidence=guess.confidence, source=guess.source)


@router.post("/text", response_model=TextDraftOut)
def capture_text(
    body: TextCaptureIn,
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> TextDraftOut:
    today = datetime.now(ZoneInfo(get_settings().brief_timezone)).date()
    draft: TextDraft = parse_sentence(body.text, today)

    transaction = draft.transaction_payload()
    product_name = draft.fields["product_name"].value
    if product_name:
        # Read-only: an existing product is matched, a new one is not created by capture.
        match = resolve_product(db, ctx.id, product_name, create=False)
        if match.entity is not None:
            transaction.pop("product_name", None)
            transaction["product_id"] = str(match.entity.id)
            draft.fields["product_name"] = FieldGuess(
                product_name, 0.95, f"existing product: {match.entity.name}"
            )
        elif match.suggestion is not None:
            draft.fields["product_name"] = FieldGuess(
                product_name,
                min(draft.fields["product_name"].confidence, 0.5),
                f"similar to existing product: {match.suggestion}",
            )

    return TextDraftOut(
        text=draft.text,
        complete=not draft.missing,
        fields={name: _field(guess) for name, guess in draft.fields.items()},
        missing=draft.missing,
        flagged=draft.flagged,
        transaction=transaction,
    )
