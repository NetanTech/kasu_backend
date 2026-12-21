"""Operator command: load official CPI figures (PRD §13).

Run it after the statistics office publishes each month's index. A month can only be loaded once.
A wrong figure is corrected in the database by hand, with the reason recorded.

    uv run python -m app.jobs.cpi load 2026-10 <index> "<publication and table>" \
        --base 2024=100 --released 2026-11-16
    uv run python -m app.jobs.cpi list

The base year is the one the figure is published on (NBS rebased its CPI, so check the release).
The release date is the day NBS published the figure, after the month ends.
"""

import argparse
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from app.core.tenancy import system_session
from app.models import CpiObservation
from app.services.inflation import SERIES, InflationError, load_index


def _month(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m").date()
    except ValueError:
        raise argparse.ArgumentTypeError("use the month as YYYY-MM, for example 2026-10") from None


def _index(value: str) -> Decimal:
    try:
        return Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("the index must be a number") from None


def _day(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise argparse.ArgumentTypeError("use the release date as YYYY-MM-DD") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load official CPI figures.")
    sub = parser.add_subparsers(dest="command", required=True)

    load = sub.add_parser("load", help="record one month's index")
    load.add_argument("month", type=_month)
    load.add_argument("index", type=_index)
    load.add_argument("source", help="the publication and table the figure is copied from")
    load.add_argument("--base", required=True, help='the index base, e.g. "2024=100"')
    load.add_argument("--released", required=True, type=_day, help="NBS release date, YYYY-MM-DD")

    sub.add_parser("list", help="show the figures loaded so far")
    args = parser.parse_args(argv)

    # Platform reference data, loaded by an operator, so it runs in system scope.
    with system_session() as db:
        if args.command == "list":
            rows = db.scalars(
                select(CpiObservation)
                .where(CpiObservation.series == SERIES)
                .order_by(CpiObservation.month)
            )
            for row in rows:
                print(
                    f"{row.month:%Y-%m}  {row.index_value}  base {row.base_year}  "
                    f"released {row.released_on:%Y-%m-%d}  {row.source}"
                )
            return 0
        try:
            row = load_index(
                db, args.month, args.index, args.source, args.base, args.released
            )
            db.commit()
        except InflationError as exc:
            db.rollback()
            print(str(exc), file=sys.stderr)
            return 1
        print(f"Loaded {row.month:%Y-%m}: {row.index_value} ({row.source})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
