from collections.abc import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import DeclarativeBase, Session, SessionTransaction, sessionmaker

from app.core.config import get_settings

TENANT_KEY = "kasu.tenant"  # session.info key: the business this session is scoped to
BYPASS_KEY = "kasu.bypass"  # session.info key: True in system scope (see app.core.tenancy)


class Base(DeclarativeBase):
    pass


engine = create_engine(get_settings().database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

_SET_CONTEXT = text(
    "SELECT set_config('app.business_id', :tenant, true), set_config('app.bypass', :bypass, true)"
)


def _apply_context(session: Session, transaction: SessionTransaction, connection: Connection):
    """Every transaction starts by telling Postgres whose rows it may see (row-level security).

    Registered here, on the Session class, so every session gets it, wherever it was created.
    """
    tenant = session.info.get(TENANT_KEY)
    bypass = bool(session.info.get(BYPASS_KEY))
    connection.execute(
        _SET_CONTEXT,
        {"tenant": str(tenant) if tenant else "", "bypass": "on" if bypass else "off"},
    )


event.listen(Session, "after_begin", _apply_context)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
