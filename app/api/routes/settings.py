"""Expense categories and alert thresholds for one business."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import BusinessContext, get_business, require
from app.core.db import get_db
from app.models.enums import Permission
from app.schemas.settings import (
    AlertSettingsOut,
    AlertSettingsUpdate,
    ExpenseCategoryCreate,
    ExpenseCategoryOut,
)
from app.services import categories

router = APIRouter(prefix="/businesses/{business_id}", tags=["settings"])


def _category_out(item: categories.CategoryView) -> ExpenseCategoryOut:
    return ExpenseCategoryOut(
        id=item.id,
        slug=item.slug,
        name=item.name,
        group=item.group,
        built_in=item.built_in,
        in_use=item.in_use,
    )


def _alerts_out(business) -> AlertSettingsOut:
    return AlertSettingsOut(
        low_stock_days=business.alert_low_stock_days,
        spending_increase_pct=business.alert_spending_increase_pct,
        personal_use_pct=business.alert_personal_use_pct,
    )


@router.get("/expense-categories", response_model=list[ExpenseCategoryOut])
def list_expense_categories(
    ctx: BusinessContext = Depends(get_business), db: Session = Depends(get_db)
) -> list[ExpenseCategoryOut]:
    return [_category_out(item) for item in categories.list_categories(db, ctx.id)]


@router.post(
    "/expense-categories",
    response_model=ExpenseCategoryOut,
    status_code=status.HTTP_201_CREATED,
)
def create_expense_category(
    body: ExpenseCategoryCreate,
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> ExpenseCategoryOut:
    try:
        created = categories.add_category(db, ctx.id, body.name, body.group)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Category already exists: {exc}"
        ) from exc
    db.commit()
    return _category_out(created)


@router.delete("/expense-categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_expense_category(
    category_id: uuid.UUID,
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> None:
    try:
        categories.delete_category(db, ctx.id, category_id)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    db.commit()


@router.get("/alert-settings", response_model=AlertSettingsOut)
def get_alert_settings(ctx: BusinessContext = Depends(get_business)) -> AlertSettingsOut:
    return _alerts_out(ctx.business)


@router.put("/alert-settings", response_model=AlertSettingsOut)
def update_alert_settings(
    body: AlertSettingsUpdate,
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> AlertSettingsOut:
    ctx.business.alert_low_stock_days = body.low_stock_days
    ctx.business.alert_spending_increase_pct = body.spending_increase_pct
    ctx.business.alert_personal_use_pct = body.personal_use_pct
    db.commit()
    db.refresh(ctx.business)
    return _alerts_out(ctx.business)
