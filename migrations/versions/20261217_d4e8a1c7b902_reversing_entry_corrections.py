"""reversing-entry correction links

Revision ID: d4e8a1c7b902
Revises: c3f8a1d6e204
Create Date: 2026-12-17 20:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4e8a1c7b902"
down_revision: str | None = "c3f8a1d6e204"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("transactions", sa.Column("reverses_id", sa.Uuid(), nullable=True))
    op.add_column("transactions", sa.Column("replaces_id", sa.Uuid(), nullable=True))
    op.add_column("transactions", sa.Column("replaced_by_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_transactions_reverses_id",
        "transactions",
        "transactions",
        ["reverses_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_transactions_replaces_id",
        "transactions",
        "transactions",
        ["replaces_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_transactions_replaced_by_id",
        "transactions",
        "transactions",
        ["replaced_by_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_transactions_reverses_id", "transactions", ["reverses_id"])
    op.create_index("ix_transactions_replaces_id", "transactions", ["replaces_id"])
    op.create_index("ix_transactions_replaced_by_id", "transactions", ["replaced_by_id"])


def downgrade() -> None:
    op.drop_index("ix_transactions_replaced_by_id", table_name="transactions")
    op.drop_index("ix_transactions_replaces_id", table_name="transactions")
    op.drop_index("ix_transactions_reverses_id", table_name="transactions")
    op.drop_constraint("fk_transactions_replaced_by_id", "transactions", type_="foreignkey")
    op.drop_constraint("fk_transactions_replaces_id", "transactions", type_="foreignkey")
    op.drop_constraint("fk_transactions_reverses_id", "transactions", type_="foreignkey")
    op.drop_column("transactions", "replaced_by_id")
    op.drop_column("transactions", "replaces_id")
    op.drop_column("transactions", "reverses_id")
