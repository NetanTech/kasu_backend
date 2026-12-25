# KASU test guide

What to test, and how to run it on your own machine. Local test data only.

## What's in this build

- **Customers:** summary figures, top customers and the customer table, from live sales.
- **Expenses:** add an expense, the recent ledger, summary cards (total, business, personal,
  owner withdrawals), the category list and the trend chart (week, month, year).

## What's not in this build

Don't report these as bugs:

- AI questions, voice and receipt capture, WhatsApp, bank connections, billing.
- Dashboard, Sales, Inventory, Cash flow, Reports and Data sources still show demo data.
- The "This Month" label on those pages is fixed to October.
- Customers: "Talk to" is empty, and "Last order" shows a dash.
- Expenses: the "Need Review (4)" tab count is demo data.

## Run it locally

You need Docker Desktop, Python with `uv`, and Node.js 20 or newer.

### 1. Backend and database

```bash
cd kasu_backend
docker compose up -d --wait            # local Postgres on port 5432
uv sync
```

Point the API at the local database. Set these in the shell you run the API from. They override
`.env`, which points at a shared development database that testers must not use:

```bash
export KASU_DATABASE_URL='postgresql+psycopg://kasu_app:kasu_app@127.0.0.1:5432/kasu'
export KASU_MIGRATIONS_DATABASE_URL='postgresql+psycopg://kasu:kasu@127.0.0.1:5432/kasu'
```

PowerShell uses `$env:KASU_DATABASE_URL = '...'`, and so on.

```bash
uv run alembic upgrade head            # create tables
psql "$KASU_MIGRATIONS_DATABASE_URL" -f scripts/app_role.sql   # runtime role
uv run uvicorn app.main:app --port 8000
```

If `psql` isn't installed, run the role script inside the container:
`docker compose exec -T db psql -U kasu -d kasu -f - < scripts/app_role.sql`.

### 2. Demo data

With the API running, in a second terminal:

```bash
uv run python scripts/seed_demo.py
```

It creates a demo account and a business called Demo Provisions with three months of sales and
expenses. Running it again does nothing if the data is already there.

Demo login:

- Email: `demo@kasu-test.com`
- Password: `KasuDemo!2026`

### 3. Web app

```bash
cd Kasu_WebApp
npm install
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000 NEXT_PUBLIC_AUTH_ENABLED=true npm run dev
```

Open http://localhost:3000, log in with the demo account, and continue through onboarding if it
asks. The business is already set up.

## Checklist

**Customers** (`/customers`)

- [ ] Active customers, new customers and average spend are shown, with numbers that match the
      seeded sales.
- [ ] Top customers include Mama Ngozi, Alhaji Musa and Iya Bola, ranked by spend.
- [ ] The table lists the same customers, with purchases, spend, average order and amount owed.
- [ ] The month label matches the current month.

**Expenses** (`/expenses`)

- [ ] Summary cards show total, business, personal and owner withdrawals for the current month.
- [ ] Click **Add expense**, enter an amount and save. The ledger shows it at the top and the
      summary and category list update.
- [ ] Enter 0 or leave the amount blank. You should see a message, not a saved record.
- [ ] Ledger filters (All, Business, Personal, Withdrawals) change the rows shown.
- [ ] Trend: switch between Week, Month and Year. The chart redraws each time.
- [ ] Top expense categories list the seeded categories with amounts and shares.

**Preview states** (for design review only)

- [ ] `/customers?preview=states` and `/expenses?preview=states` cycle through loading, empty,
      error and demo views.

## Reporting a problem

Send the page, what you clicked, what you expected, what happened, and a screenshot. Include the
time and the demo account, so the data can be checked.
