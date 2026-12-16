"""Row-level security on every business-owned table (PRD §32).

A row is visible, and can be written, only when its business is the tenant of the transaction
(`app.business_id`, set by the API after membership is checked) or the session is in system
scope (`app.bypass`, see app/core/tenancy.py). Both settings are transaction-local.

FORCE makes the policies apply to the table owner too, so a misconfigured connection can't
skip them. The superuser and roles with BYPASSRLS still skip them; the runtime role must be
neither (see scripts/app_role.sql).

Any new table with a business_id column needs the same policy. tests/test_rls.py fails if one
is missing.

Revision ID: a1f3c9e2b7d4
Revises: 6c8b03270387
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a1f3c9e2b7d4"
down_revision: str | None = "6c8b03270387"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Tables whose rows belong to one business through a business_id column.
TENANT_TABLES = (
    "access_denials",
    "audit_events",
    "business_members",
    "consent_records",
    "counterparties",
    "import_batches",
    "import_rows",
    "invitations",
    "notifications",
    "product_aliases",
    "product_units",
    "products",
    "stock_counts",
    "subscriptions",
    "transaction_events",
    "transactions",
    "weekly_briefs",
)


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION kasu_tenant() RETURNS uuid LANGUAGE sql STABLE AS $$
            SELECT NULLIF(current_setting('app.business_id', true), '')::uuid
        $$;
        """
    )
    op.execute(
        """
        CREATE FUNCTION kasu_bypass() RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT coalesce(current_setting('app.bypass', true), '') = 'on'
        $$;
        """
    )

    op.execute("ALTER TABLE businesses ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE businesses FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON businesses "
        "USING (id = kasu_tenant() OR kasu_bypass()) "
        "WITH CHECK (id = kasu_tenant() OR kasu_bypass())"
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
    for table in ("businesses", *TENANT_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP FUNCTION IF EXISTS kasu_bypass()")
    op.execute("DROP FUNCTION IF EXISTS kasu_tenant()")
