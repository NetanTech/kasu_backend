"""Operator commands for partners (PRD §29.1). Partners are onboarded by hand, not self-service.

    uv run python -m app.jobs.partners create "Mainstreet MFB" institution   # prints the key once
    uv run python -m app.jobs.partners new-key <partner_id>                 # another key
    uv run python -m app.jobs.partners suspend <partner_id>                 # cuts off every key

The key is shown once. Only its hash is stored, so a lost key is replaced with `new-key`.
"""

import argparse
import sys
import uuid

from app.core.tenancy import system_session
from app.models import Partner
from app.services import partners

KINDS = ("institution", "software")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create", help="create a partner and its first key")
    create.add_argument("name")
    create.add_argument("kind", choices=KINDS)

    new_key = sub.add_parser("new-key", help="issue another key for a partner")
    new_key.add_argument("partner_id", type=uuid.UUID)

    suspend = sub.add_parser("suspend", help="suspend a partner: every key stops working")
    suspend.add_argument("partner_id", type=uuid.UUID)

    args = parser.parse_args(argv)
    with system_session() as db:
        if args.command == "create":
            partner = partners.create_partner(db, args.name, args.kind)
            key = partners.issue_key(db, partner)
            db.commit()
            print(f"partner {partner.id} ({partner.name})")
            print(f"key (shown once): {key}")
            return 0

        partner = db.get(Partner, args.partner_id)
        if partner is None:
            print(f"No partner {args.partner_id}", file=sys.stderr)
            return 1
        if args.command == "new-key":
            key = partners.issue_key(db, partner)
            db.commit()
            print(f"key for {partner.name} (shown once): {key}")
        else:
            partner.status = "suspended"
            db.commit()
            print(f"{partner.name} suspended")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
