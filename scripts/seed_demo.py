"""Create a demo trader, business and a few months of records for manual testing.

Talks only to the public API, so it works against any running environment:

    uv run python scripts/seed_demo.py                       # http://localhost:8000
    uv run python scripts/seed_demo.py --base-url https://staging.example.com

Safe to run twice: if the demo account already has records, it prints what it found and stops.
Local test data only. Do not run against production.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import date, timedelta

DEMO_EMAIL = "demo@kasu-test.com"
DEMO_PASSWORD = "KasuDemo!2026"
DEMO_NAME = "Demo Trader"
BUSINESS_NAME = "Demo Provisions"


def call(base: str, method: str, path: str, token: str | None = None, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{base}{path}", data=data, method=method)
    req.add_header("content-type", "application/json")
    if token:
        req.add_header("authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            raw = res.read()
            return res.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as err:
        raw = err.read()
        try:
            return err.code, json.loads(raw)
        except ValueError:
            return err.code, raw.decode(errors="replace")


def sign_in(base: str) -> str:
    status, body = call(
        base, "POST", "/v1/auth/login", body={"email": DEMO_EMAIL, "password": DEMO_PASSWORD}
    )
    if status == 200:
        return body["access_token"]
    status, body = call(
        base,
        "POST",
        "/v1/auth/register",
        body={"email": DEMO_EMAIL, "full_name": DEMO_NAME, "password": DEMO_PASSWORD},
    )
    if status != 201:
        sys.exit(f"Could not create the demo account: {status} {body}")
    return body["access_token"]


def ensure_business(base: str, token: str) -> str:
    status, body = call(base, "GET", "/v1/businesses", token)
    if status != 200:
        sys.exit(f"Could not list businesses: {status} {body}")
    items = body if isinstance(body, list) else body.get("items", [])
    for biz in items:
        if biz["name"] == BUSINESS_NAME:
            return biz["id"]
    status, body = call(
        base,
        "POST",
        "/v1/businesses",
        token,
        {"name": BUSINESS_NAME, "sector": "retail", "opening_cash": "150000.00"},
    )
    if status != 201:
        sys.exit(f"Could not create the business: {status} {body}")
    return body["id"]


def month_day(year: int, month: int, day: int) -> str:
    """A date inside a month, clamped so February and short months stay valid."""
    first = date(year, month, 1)
    next_first = date(year + (month // 12), month % 12 + 1, 1)
    last = (next_first - timedelta(days=1)).day
    return first.replace(day=min(day, last)).isoformat()


def months_back(today: date, n: int) -> tuple[int, int]:
    y, m = today.year, today.month - n
    while m <= 0:
        m += 12
        y -= 1
    return y, m


SALES = [
    # (day, quantity, unit, product, amount, customer, settlement)
    (3, "5", "bag", "Rice", "225000.00", "Mama Ngozi", "paid"),
    (6, "10", "carton", "Indomie", "120000.00", "Alhaji Musa", "paid"),
    (9, "2", "bag", "Beans", "96000.00", "Mama Ngozi", "credit"),
    (14, "20", "litre", "Groundnut oil", "84000.00", None, "paid"),
    (18, "3", "bag", "Rice", "138000.00", "Iya Bola", "credit"),
    (24, "8", "carton", "Indomie", "96000.00", "Alhaji Musa", "paid"),
]

EXPENSES = [
    # (day, kind, category, amount, description)
    (2, "expense", "rent", "60000.00", "Shop rent"),
    (5, "expense", "transport", "8500.00", "Keke to market"),
    (12, "expense", "electricity", "15000.00", "Light bill"),
    (16, "personal_expense", "food", "12000.00", "Family food"),
    (20, "owner_withdrawal", None, "50000.00", "Owner cash"),
    (26, "expense", "packaging", "7200.00", "Nylon and sacks"),
]


def seed_month(base: str, token: str, biz: str, year: int, month: int, today: date) -> int:
    created = 0
    for day, qty, unit, product, amount, customer, settlement in SALES:
        occurred = month_day(year, month, day)
        if occurred > today.isoformat():
            continue  # the API rejects future dates
        body = {
            "kind": "sale",
            "occurred_on": occurred,
            "amount": amount,
            "quantity": qty,
            "unit": unit,
            "product_name": product,
            "product_is_new": False,
            "settlement": settlement,
        }
        if customer:
            body["counterparty_name"] = customer
        status, resp = call(base, "POST", f"/v1/businesses/{biz}/transactions", token, body)
        created += int(status == 201)
        if status != 201:
            print(f"  sale skipped ({status}): {str(resp)[:120]}")
    for day, kind, category, amount, description in EXPENSES:
        occurred = month_day(year, month, day)
        if occurred > today.isoformat():
            continue
        body = {
            "kind": kind,
            "occurred_on": occurred,
            "amount": amount,
            "description": description,
            "settlement": "paid",
        }
        if category:
            body["category"] = category
        status, resp = call(base, "POST", f"/v1/businesses/{biz}/transactions", token, body)
        created += int(status == 201)
        if status != 201:
            print(f"  expense skipped ({status}): {str(resp)[:120]}")
    return created


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--base-url", default="http://localhost:8000", help="API root, no /v1 suffix"
    )
    parser.add_argument("--months", type=int, default=3, help="months of history to create (1-6)")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    months = max(1, min(6, args.months))

    token = sign_in(base)
    biz = ensure_business(base, token)

    status, existing = call(base, "GET", f"/v1/businesses/{biz}/transactions?limit=1", token)
    if status == 200 and isinstance(existing, dict) and existing.get("total", 0) > 0:
        print(f"Demo data already present ({existing['total']} records). Nothing created.")
        print_login(base, biz)
        return

    today = date.today()
    total = 0
    for n in range(months, 0, -1):
        y, m = months_back(today, n - 1)
        print(f"Seeding {y}-{m:02d} ...")
        total += seed_month(base, token, biz, y, m, today)
    print(f"Created {total} records across {months} month(s).")
    print_login(base, biz)


def print_login(base: str, biz: str) -> None:
    print()
    print("Demo login")
    print(f"  Email:       {DEMO_EMAIL}")
    print(f"  Password:    {DEMO_PASSWORD}")
    print(f"  Business ID: {biz}")
    print(f"  API:         {base}")


if __name__ == "__main__":
    main()
