"""Operator command: set a business's plan (PRD §29).

Plans can't be changed through the API yet, because no payment provider is wired. Run this after
a payment (or an agreement) is confirmed:

    uv run python -m app.jobs.set_plan <business_id> <free|starter|growth|business|accountant>
"""

import argparse
import sys
import uuid

from app.core.tenancy import system_session
from app.models import Business
from app.models.enums import Plan
from app.services.billing import set_plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set a business's plan.")
    parser.add_argument("business_id", type=uuid.UUID)
    parser.add_argument("plan", choices=[p.value for p in Plan])
    args = parser.parse_args(argv)

    # An operator action on any business, so it runs in system scope.
    with system_session() as db:
        business = db.get(Business, args.business_id)
        if business is None:
            print(f"No business {args.business_id}", file=sys.stderr)
            return 1
        set_plan(db, business.id, Plan(args.plan))
        db.commit()
        print(f"{business.name}: plan set to {args.plan}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
