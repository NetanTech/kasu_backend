"""Row-level security (PRD §32): the database refuses rows from another business, even when a
query forgets its filter. The suite runs as the runtime role, so these policies are live."""

import uuid

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.core.db import Base, SessionLocal
from app.core.tenancy import set_tenant, system_scope, system_session
from app.models import Business, BusinessMember, Transaction
from app.models.enums import MemberRole
from tests.conftest import register

SALE = {"kind": "sale", "occurred_on": "2026-10-05", "amount": "25000"}


def _business(client, headers, name: str) -> str:
    res = client.post("/v1/businesses", json={"name": name}, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def test_the_suite_runs_as_a_role_rls_applies_to(db):
    role = db.execute(
        text(
            "SELECT rolsuper, rolbypassrls, current_user FROM pg_roles WHERE rolname = current_user"
        )
    ).one()
    assert role.rolsuper is False
    assert role.rolbypassrls is False
    assert role.current_user == "kasu_app"


def test_every_business_table_has_a_forced_tenant_policy(db):
    expected = {"businesses"} | {
        table.name for table in Base.metadata.tables.values() if "business_id" in table.c
    }
    rows = db.execute(
        text(
            """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                   EXISTS (SELECT 1 FROM pg_policies p
                           WHERE p.tablename = c.relname AND p.policyname = 'tenant_isolation')
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r'
            """
        )
    ).all()
    by_name = {r[0]: r[1:] for r in rows}
    missing = sorted(
        name for name in expected if name not in by_name or by_name[name] != (True, True, True)
    )
    assert not missing, (
        f"tables without a forced tenant policy (add them to migration rls): {missing}"
    )


def test_a_tenant_sees_only_its_own_rows(client):
    alice = register(client)
    bob = register(client)
    alice_biz = _business(client, alice, "Alice Stores")
    bob_biz = _business(client, bob, "Bob Stores")
    for base, headers in ((alice_biz, alice), (bob_biz, bob)):
        res = client.post(f"/v1/businesses/{base}/transactions", json=SALE, headers=headers)
        assert res.status_code == 201, res.text

    session = SessionLocal()
    try:
        set_tenant(session, uuid.UUID(alice_biz))
        assert session.scalar(select(func.count()).select_from(Transaction)) == 1
        assert session.scalar(select(func.count()).select_from(Business)) == 1

        set_tenant(session, uuid.UUID(bob_biz))
        assert session.scalar(select(func.count()).select_from(Transaction)) == 1
        assert session.scalars(select(Business.name)).one() == "Bob Stores"
    finally:
        session.close()


def test_no_tenant_means_no_rows(client):
    """A session that never set a tenant sees nothing. A route that forgets gets no data."""
    alice = register(client)
    alice_biz = _business(client, alice, "Alice Stores")
    res = client.post(f"/v1/businesses/{alice_biz}/transactions", json=SALE, headers=alice)
    assert res.status_code == 201, res.text

    session = SessionLocal()
    try:
        assert session.scalar(select(func.count()).select_from(Transaction)) == 0
        assert session.scalar(select(func.count()).select_from(Business)) == 0
    finally:
        session.close()


def test_a_tenant_cannot_write_into_another_business(client):
    alice = register(client)
    bob = register(client)
    alice_biz = _business(client, alice, "Alice Stores")
    bob_biz = _business(client, bob, "Bob Stores")
    alice_user = client.get("/v1/auth/me", headers=alice).json()["id"]

    session = SessionLocal()
    try:
        set_tenant(session, uuid.UUID(alice_biz))
        # Adding someone to Bob's business from Alice's tenant is refused by the database.
        session.add(
            BusinessMember(
                business_id=uuid.UUID(bob_biz),
                user_id=uuid.UUID(alice_user),
                role=MemberRole.VIEWER,
            )
        )
        with pytest.raises(DBAPIError, match="row-level security"):
            session.flush()
    finally:
        session.rollback()
        session.close()

    # Updates to another business match no rows: they are invisible, not errors.
    session = SessionLocal()
    try:
        set_tenant(session, uuid.UUID(alice_biz))
        changed = session.execute(
            text("UPDATE businesses SET name = 'hacked' WHERE id = :id"), {"id": bob_biz}
        ).rowcount
        session.commit()
        assert changed == 0
    finally:
        session.close()
    assert client.get(f"/v1/businesses/{bob_biz}", headers=bob).json()["name"] == "Bob Stores"


def test_system_scope_ends_when_it_is_left(client):
    alice = register(client)
    bob = register(client)
    alice_biz = _business(client, alice, "Alice Stores")
    bob_biz = _business(client, bob, "Bob Stores")
    for base, headers in ((alice_biz, alice), (bob_biz, bob)):
        client.post(f"/v1/businesses/{base}/transactions", json=SALE, headers=headers)

    session = SessionLocal()
    try:
        set_tenant(session, uuid.UUID(alice_biz))
        with system_scope(session):
            assert session.scalar(select(func.count()).select_from(Transaction)) == 2
        assert session.scalar(select(func.count()).select_from(Transaction)) == 1
    finally:
        session.close()


def test_system_sessions_see_every_business(client):
    alice = register(client)
    bob = register(client)
    _business(client, alice, "Alice Stores")
    _business(client, bob, "Bob Stores")
    session = system_session()
    try:
        assert session.scalar(select(func.count()).select_from(Business)) == 2
    finally:
        session.close()
