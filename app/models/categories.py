import uuid

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAt, UUIDPk, str_enum
from app.models.enums import ExpenseCategoryGroup


class ExpenseCategory(UUIDPk, CreatedAt, Base):
    """A category the business added in settings. Built-in categories are not stored here."""

    __tablename__ = "expense_categories"
    __table_args__ = (UniqueConstraint("business_id", "category_group", "slug"),)

    business_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    category_group: Mapped[ExpenseCategoryGroup] = mapped_column(str_enum(ExpenseCategoryGroup))
    slug: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(100))
