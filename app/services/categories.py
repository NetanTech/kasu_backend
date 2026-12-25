"""Expense category catalogue for settings.

Built-in categories are always listed. A business can add its own. Categories already used on
expenses also appear, so a name typed while recording is not lost. A category in use cannot be
removed.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ExpenseCategory, Transaction
from app.models.enums import LIVE_STATUSES, ExpenseCategoryGroup, TransactionKind
from app.services.classification import EXPENSE_CATEGORIES, normalize_category
from app.services.normalization import normalize_key

BUSINESS_LABELS = {
    "rent": "Rent",
    "salaries": "Salaries",
    "transport": "Transport",
    "fuel": "Fuel",
    "utilities": "Utilities",
    "communication": "Communication",
    "marketing": "Marketing",
    "repairs": "Repairs",
    "supplies": "Supplies",
    "bank_charges": "Bank charges",
    "taxes_levies": "Taxes and levies",
    "other": "Others",
}

PERSONAL_DEFAULTS = (
    ("household", "Household"),
    ("school_fees", "School fees"),
    ("personal_transport", "Personal transport"),
    ("family", "Family"),
    ("other", "Others"),
)

DEFAULT_ALERTS = {
    "low_stock_days": 16,
    "spending_increase_pct": 25,
    "personal_use_pct": 80,
}


@dataclass(frozen=True)
class CategoryView:
    id: uuid.UUID | None
    slug: str
    name: str
    group: ExpenseCategoryGroup
    built_in: bool
    in_use: bool


def category_slug(name: str) -> str | None:
    key = normalize_key(name).replace(" ", "_")
    return key[:100] or None


def display_name(slug: str, group: ExpenseCategoryGroup, stored: str | None = None) -> str:
    if stored:
        return stored
    if group == ExpenseCategoryGroup.BUSINESS and slug in BUSINESS_LABELS:
        return BUSINESS_LABELS[slug]
    for default_slug, label in PERSONAL_DEFAULTS:
        if group == ExpenseCategoryGroup.PERSONAL and slug == default_slug:
            return label
    return slug.replace("_", " ").capitalize()


def _used_slugs(db: Session, business_id: uuid.UUID) -> dict[ExpenseCategoryGroup, set[str]]:
    rows = db.execute(
        select(Transaction.kind, Transaction.category).where(
            Transaction.business_id == business_id,
            Transaction.status.in_(LIVE_STATUSES),
            Transaction.kind.in_((TransactionKind.EXPENSE, TransactionKind.PERSONAL_EXPENSE)),
            Transaction.category.is_not(None),
        )
    ).all()
    used: dict[ExpenseCategoryGroup, set[str]] = {
        ExpenseCategoryGroup.BUSINESS: set(),
        ExpenseCategoryGroup.PERSONAL: set(),
    }
    for kind, category in rows:
        slug = normalize_category(category) or category_slug(category or "")
        if not slug:
            continue
        group = (
            ExpenseCategoryGroup.PERSONAL
            if kind == TransactionKind.PERSONAL_EXPENSE
            else ExpenseCategoryGroup.BUSINESS
        )
        used[group].add(slug)
    return used


def list_categories(db: Session, business_id: uuid.UUID) -> list[CategoryView]:
    used = _used_slugs(db, business_id)
    custom = list(
        db.scalars(
            select(ExpenseCategory)
            .where(ExpenseCategory.business_id == business_id)
            .order_by(ExpenseCategory.name)
        )
    )
    custom_by_key = {(row.category_group, row.slug): row for row in custom}

    views: list[CategoryView] = []
    seen: set[tuple[ExpenseCategoryGroup, str]] = set()

    def add(
        group: ExpenseCategoryGroup,
        slug: str,
        *,
        name: str | None = None,
        built_in: bool = False,
        row: ExpenseCategory | None = None,
    ) -> None:
        key = (group, slug)
        if key in seen:
            return
        seen.add(key)
        views.append(
            CategoryView(
                id=row.id if row else None,
                slug=slug,
                name=display_name(slug, group, name),
                group=group,
                built_in=built_in,
                in_use=slug in used[group],
            )
        )

    for slug in EXPENSE_CATEGORIES:
        add(ExpenseCategoryGroup.BUSINESS, slug, built_in=True)
    for slug, label in PERSONAL_DEFAULTS:
        add(ExpenseCategoryGroup.PERSONAL, slug, name=label, built_in=True)

    for row in custom:
        add(row.category_group, row.slug, name=row.name, row=row)

    for group, slugs in used.items():
        for slug in sorted(slugs):
            row = custom_by_key.get((group, slug))
            add(group, slug, name=row.name if row else None, row=row)

    return views


def add_category(
    db: Session, business_id: uuid.UUID, name: str, group: ExpenseCategoryGroup
) -> CategoryView:
    cleaned = " ".join(name.split())
    slug = category_slug(cleaned)
    if not slug:
        raise ValueError("Enter a category name")

    existing = next(
        (item for item in list_categories(db, business_id) if item.group == group and item.slug == slug),
        None,
    )
    if existing:
        raise FileExistsError(existing.name)

    row = ExpenseCategory(
        business_id=business_id,
        category_group=group,
        slug=slug,
        name=cleaned[:100],
    )
    db.add(row)
    db.flush()
    return CategoryView(
        id=row.id,
        slug=row.slug,
        name=row.name,
        group=row.category_group,
        built_in=False,
        in_use=False,
    )


def delete_category(db: Session, business_id: uuid.UUID, category_id: uuid.UUID) -> None:
    row = db.scalar(
        select(ExpenseCategory).where(
            ExpenseCategory.id == category_id, ExpenseCategory.business_id == business_id
        )
    )
    if row is None:
        raise LookupError("Category not found")
    used = _used_slugs(db, business_id)
    if row.slug in used[row.category_group]:
        raise PermissionError("A category that is in use cannot be removed")
    db.delete(row)
