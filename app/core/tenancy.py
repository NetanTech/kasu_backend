"""Row-level security: the database itself refuses rows from another business (PRD §32).

Every business-owned table has a policy: a row is visible, and can be written, only when its
`business_id` is the tenant of the current transaction (or the session is in system scope).
The tenant lives in the database session, not in the query, so a route that forgets a filter
still cannot read another business's rows.

How it reaches the database: each transaction starts by setting two transaction-local settings
from `session.info` (see `app.core.db._apply_context`). The policies in migration `rls` read them.

- No tenant and no system scope: every business-owned row is hidden, and writes are refused.
- `set_tenant(db, id)`: the request has confirmed membership in `id`. Use it in `get_business`.
- `system_scope(db)`: a deliberate cross-tenant operation (listed in the README). Keep the scope
  as small as possible and filter by the user or token the work acts for.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.db import BYPASS_KEY, TENANT_KEY, SessionLocal


def set_tenant(db: Session, business_id: uuid.UUID) -> None:
    """Scope this session to one business. Call only after membership has been checked."""
    db.info[TENANT_KEY] = business_id
    db.execute(
        text("SELECT set_config('app.business_id', :tenant, true)"),
        {"tenant": str(business_id)},
    )


@contextmanager
def system_scope(db: Session) -> Iterator[Session]:
    """Let this session read and write every business. Restores the previous scope on exit.

    Only for work that is cross-tenant by design, and always filtered by the user or token the
    work acts for. Never use it to skip a tenant check on a business-scoped route.
    """
    previous = bool(db.info.get(BYPASS_KEY))
    db.info[BYPASS_KEY] = True
    db.execute(text("SELECT set_config('app.bypass', 'on', true)"))
    try:
        yield db
    finally:
        db.info[BYPASS_KEY] = previous
        # After a commit there is no open transaction; the next one reads session.info anyway.
        if db.in_transaction():
            db.execute(
                text("SELECT set_config('app.bypass', :bypass, true)"),
                {"bypass": "on" if previous else "off"},
            )


def system_session() -> Session:
    """A new session in system scope, for jobs, logging and other work outside a request."""
    session = SessionLocal()
    session.info[BYPASS_KEY] = True
    return session
