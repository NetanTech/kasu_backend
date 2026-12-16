"""sync operations

Revision ID: c3f8a1d6e204
Revises: b7d2c5e1a903
Create Date: 2026-12-15 01:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3f8a1d6e204"
down_revision: str | None = "b7d2c5e1a903"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_TABLES = ("sync_operations",)


def upgrade() -> None:
    op.create_table(
        "sync_operations",
        sa.Column("business_id", sa.Uuid(), nullable=False),
        sa.Column("client_ref", sa.String(length=200), nullable=False),
        sa.Column(
            "entity_type",
            sa.Enum(
                "transaction",
                "product",
                name="syncentitytype",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("entity_id", sa.Uuid(), nullable=True),
        sa.Column(
            "op",
            sa.Enum(
                "create",
                "correct",
                "void",
                name="syncopkind",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "accepted",
                "needs_review",
                "rejected",
                "resolved",
                name="syncopstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("base_version", sa.Integer(), nullable=True),
        sa.Column("server_version", sa.Integer(), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("server_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("resolution", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("notice", sa.Text(), nullable=True),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["business_id"], ["businesses.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_sync_operations_business_id"), "sync_operations", ["business_id"], unique=False
    )
    op.create_index(
        "ix_sync_operations_business_client_ref",
        "sync_operations",
        ["business_id", "client_ref"],
        unique=False,
    )
    op.create_index(
        "ix_sync_operations_business_status",
        "sync_operations",
        ["business_id", "status"],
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
    op.drop_index("ix_sync_operations_business_status", table_name="sync_operations")
    op.drop_index("ix_sync_operations_business_client_ref", table_name="sync_operations")
    op.drop_index(op.f("ix_sync_operations_business_id"), table_name="sync_operations")
    op.drop_table("sync_operations")
