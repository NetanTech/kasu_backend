"""Ask a business question and get an answer from computed ledger figures."""

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import BusinessContext, require
from app.core.clock import local_today
from app.core.db import get_db
from app.models.enums import AnalyticsEventName, Permission
from app.schemas.questions import QuestionIn, QuestionOut
from app.services import analytics
from app.services.intelligence import build_snapshot
from app.services.product_metrics import emit_once
from app.services.questions import answer_question

router = APIRouter(prefix="/businesses/{business_id}", tags=["questions"])

MAX_RANGE_DAYS = 366 * 3
DEFAULT_DAYS = 30


def _range(start: date | None, end: date | None) -> tuple[date, date]:
    """Default: the last 30 days, including today."""
    end = end or local_today()
    start = start or (end - timedelta(days=DEFAULT_DAYS - 1))
    if start > end:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "start must be before end")
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Date range is too long")
    return start, end


@router.post("/questions", response_model=QuestionOut)
def ask_question(
    body: QuestionIn,
    ctx: BusinessContext = Depends(require(Permission.VIEW_FINANCIALS)),
    db: Session = Depends(get_db),
) -> QuestionOut:
    question = body.question.strip()
    if not question:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "question is required")
    start, end = _range(body.start, body.end)
    snap = build_snapshot(analytics.LedgerView(db, ctx.id, end), start, end)
    answer = answer_question(question, snap)
    emit_once(db, ctx.id, AnalyticsEventName.FIRST_QUESTION, user_id=ctx.user.id, source="ask")
    db.commit()
    return QuestionOut.model_validate(answer)
