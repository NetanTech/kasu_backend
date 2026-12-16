"""Operator command: product analytics report (PRD §30 / D8).

uv run python -m app.jobs.product_metrics report
"""

import argparse
import json
import sys

from app.core.tenancy import system_session
from app.services.product_metrics import report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Product analytics metrics (PRD §30).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("report", help="print engagement and retention vs pilot targets")
    args = parser.parse_args(argv)

    if args.command == "report":
        with system_session() as db:
            print(json.dumps(report(db), indent=2, default=str))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
