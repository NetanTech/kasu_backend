"""expense categories and alert settings

Revision ID: f6a0c3d8e214
Revises: e5f9b2a7c103
Create Date: 2026-12-23 22:50:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f6a0c3d8e214"
down_revision: str | None = "e5f9b2a7c103"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_TABLES = ("expense_categories",)


def upgrade() -> None:
    op.add_column(
        "businesses",
        sa.Column("alert_low_stock_days", sa.Integer(), server_default="16", nullable=False),
    )
    op.add_column(
        "businesses",
        sa.Column(
            "alert_spending_increase_pct", sa.Integer(), server_default="25", nullable=False
        ),
    )
    op.add_column(
        "businesses",
        sa.Column("alert_personal_use_pct", sa.Integer(), server_default="80", nullable=False),
    )
    op.create_table(
        "expense_categories",
        sa.Column("business_id", sa.Uuid(), nullable=False),
        sa.Column("category_group", sa.String(length=32), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["business_id"], ["businesses.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("business_id", "category_group", "slug"),
    )
    op.create_index(
        op.f("ix_expense_categories_business_id"),
        "expense_categories",
        ["business_id"],
        unique=False,
    )

    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (business_id = kasu_tenant() OR kasu_bypass()) "
            "WITH CHECK (business_id = kasu_tenant() OR kasu_bypass())"
        )


def downgrade() -> None:
    for table in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.drop_index(op.f("ix_expense_categories_business_id"), table_name="expense_categories")
    op.drop_table("expense_categories")
    op.drop_column("businesses", "alert_personal_use_pct")
    op.drop_column("businesses", "alert_spending_increase_pct")
    op.drop_column("businesses", "alert_low_stock_days")
