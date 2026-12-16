"""business opening cash

Revision ID: a8c1e4f2b9d0
Revises: c9e72bd9a1ea
Create Date: 2026-12-14 23:35:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a8c1e4f2b9d0"
down_revision: str | None = "c9e72bd9a1ea"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "businesses",
        sa.Column("opening_cash_minor", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column("businesses", sa.Column("opening_cash_as_of", sa.Date(), nullable=True))
    # server_default only for existing rows; new rows use the model default.
    op.alter_column("businesses", "opening_cash_minor", server_default=None)


def downgrade() -> None:
    op.drop_column("businesses", "opening_cash_as_of")
    op.drop_column("businesses", "opening_cash_minor")
