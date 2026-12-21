"""CPI base year and release date

Revision ID: e5f9b2a7c103
Revises: d4e8a1c7b902
Create Date: 2026-12-22 09:00:00.000000

The columns are required. cpi_observations has no rows yet, so there is nothing to backfill. A
future migration that adds rows to a populated table must supply both values for each row.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5f9b2a7c103"
down_revision: str | None = "d4e8a1c7b902"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cpi_observations", sa.Column("base_year", sa.String(length=40), nullable=False)
    )
    op.add_column("cpi_observations", sa.Column("released_on", sa.Date(), nullable=False))


def downgrade() -> None:
    op.drop_column("cpi_observations", "released_on")
    op.drop_column("cpi_observations", "base_year")
