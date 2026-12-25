# KASU Backend

API for **KASU: Your AI Business Analyst**: turns messy business records (Excel, CSV, PDF, and
soon receipts, voice and text) into a structured Business Memory, then explains revenue, profit, cash
flow and business-vs-personal spending with explicit confidence.

## Stack

Python 3.12+ · FastAPI · PostgreSQL 16 · SQLAlchemy 2 · Alembic · uv

## Getting started

```bash
cp .env.example .env            # then set KASU_JWT_SECRET
docker compose up -d --wait     # Postgres (creates `kasu` and `kasu_test` databases)
uv sync                         # install dependencies into .venv
uv run alembic upgrade head     # create tables (as the owner: KASU_MIGRATIONS_DATABASE_URL)
psql "$KASU_MIGRATIONS_DATABASE_URL" -f scripts/app_role.sql   # the runtime role (see below)
uv run uvicorn app.main:app --reload
```

**Two database roles.** Migrations run as the owner (`KASU_MIGRATIONS_DATABASE_URL`). The API and
jobs run as `kasu_app` (`KASU_DATABASE_URL`), which owns nothing and isn't a superuser. Row-level
security only applies to that second kind of role, so a superuser connection would silently skip
every tenant check. `scripts/app_role.sql` creates `kasu_app` and its grants; give it a login
password before production (`ALTER ROLE kasu_app LOGIN PASSWORD '...'`). In `.env`:

```bash
KASU_DATABASE_URL=postgresql+psycopg://kasu_app:kasu_app@127.0.0.1:5432/kasu
KASU_MIGRATIONS_DATABASE_URL=postgresql+psycopg://kasu:kasu@127.0.0.1:5432/kasu
```

Interactive API docs: http://localhost:8000/docs

```bash
uv run pytest                   # tests (uses the kasu_test database, wiped per run)
uv run ruff check . && uv run ruff format .
uv run alembic revision --autogenerate -m "describe change"   # after changing models
uv run python -m app.evaluation            # extraction accuracy report (KASU-018 targets)
uv run python -m app.jobs.data_quality     # platform-wide unresolved/correction rates
uv run python -m app.jobs.product_metrics report  # §30 engagement vs D8 pilot targets
```

## Scheduled jobs

```bash
# Weekly Business Brief: every Monday 06:00 Lagos time, for the Monday–Sunday week just ended.
# Idempotent (one brief per business per week); exits non-zero if any business failed.
0 6 * * 1  cd /srv/kasu && uv run python -m app.jobs.weekly_briefs
```

## Layout

```
app/
  core/          config, database session, password hashing + JWT
  models/        SQLAlchemy models (tenancy, ledger, memory, imports) + enums
  schemas/       Pydantic request/response models
  api/           FastAPI dependencies (auth, tenant scoping) and routes under /v1
  services/
    ledger.py          the only code that writes transactions; every write emits an event
    normalization.py   amounts (₦5,000 / 5k / (2,500)), day-first dates, Excel serials, name keys
    classification.py  rule-based kind/category guesses with confidence
    capture_text.py    one typed sentence -> draft transaction, per-field confidence (English)
    memory.py          product/customer/supplier resolution via aliases; asks when ambiguous
    imports/           read file (CSV, Excel, PDF tables) -> detect headers/columns -> stage
                       rows -> review -> commit
    analytics.py       LedgerView (ledger loaded + WAC-walked once per request); overview,
                       trends, product performance, expense breakdown
    inventory.py       stock (counted or estimated), days left, fast/slow/dead stock, reorder
    stock_counts.py    physical stock counts: record, void, live variance vs records
    team.py            invitations, roles, removal, ownership transfer, audit log
    customers.py       new vs returning, top/dormant customers, concentration, who owes you
    intelligence.py    rule-based insights (what happened / why / evidence / what to do) and
                       the Business Health Score
    reports.py         Weekly Business Brief (with WhatsApp-ready text) and dashboard payload
    briefs.py          weekly generation, in-app delivery, open-rate tracking
    security.py        AccessDenied: refused requests are answered *and* logged
    data_quality.py    unresolved-record rate, critical-field correction rate
    export.py          business and account export (documented JSON, see "Data export")
    deletion.py        business deletion with a receipt; account anonymization
  evaluation/    labelled Nigerian-style records + accuracy harness (≥98% fields, ≥95% precision)
  jobs/          command-line jobs run by cron (weekly briefs, data-quality report)
migrations/      Alembic migrations
tests/           API-level tests against real Postgres
```

## Key design decisions

| PRD requirement | How it's implemented |
| --- | --- |
| Corrections auditable, never silently overwritten (§20, D7) | A correction never edits the recorded amounts. The old row is marked `reversed`, a reversing entry is appended, and a replacement carries the corrected values. `transaction_events` is an append-only log with a full snapshot + diff per change. A DB trigger blocks `UPDATE` on events. Voiding keeps the row. `GET` and `PATCH` on the first id follow the chain to the live replacement. Lists, analytics and plan limits count only live rows. |
| Tenant isolation (§32) | Every business-owned row has `business_id`. All routes resolve the tenant via `get_business`, which returns 404 for non-members. |
| Ask, don't guess (§7.1, §9) | Imports are staged. Rows carry per-field confidence and issues. Blocking issues → row becomes `unresolved` on commit. Non-blocking doubts → transaction stored as `provisional`. Near-miss product names ("Golden Peny" vs "Golden Penny") raise a question instead of auto-merging. |
| Low-confidence data can't drive high-confidence output (§19) | Analytics exclude provisional transactions by default and report what was left out. Every figure is labelled `basis: known \| calculated \| estimated \| recommended \| forecast` (PRD §19); responses include a confidence level with plain-language reasons. |
| Business vs Personal (§6, §12) | `personal_expense` and `owner_withdrawal` are cash out but never reduce operating profit. Overview reports `retained_in_business`. |
| Profit ≠ cash (§11) | `settlement: paid \| credit`. Credit sales are revenue, not cash. Receivables/payables are derived from credit entries and `customer_payment` / `supplier_payment`. Each business has an editable `opening_cash` (and optional `as_of` date). The overview returns `cash_balance` and a D5 `cash_bridge` (profit, stock, debts, withdrawals, capital, equipment, mandatory unexplained difference) that ties opening cash to closing cash. |
| Product analytics (§30) | Append-only `analytics_events` (signup, first_import, first_dashboard, first_question, recorded). `recorded` is a confirmed ledger write (D8). Engagement rates use businesses activated in the past 90 days; Day N retention is active within days N to N+6. Operator report: `uv run python -m app.jobs.product_metrics report` (pilot targets). |
| WAC costing (§10.3) | COGS uses weighted-average cost per product when purchases and sales carry quantity. Otherwise falls back to purchases-in-period and labels profit **estimated**. |
| Offline sync (§7.4 / D7) | `client_ref` is unique per business. Re-sending returns the live transaction (200) instead of duplicating, including after a correction. Creates and corrections can record `sync_operations`; `GET /businesses/{id}/sync` returns status. A stale `base_version` that changes material fields is held as `needs_review` (both versions logged) unless the owner wins. Resolve with `POST .../sync/{id}/resolve`. Corrections are reversing entries, not in-place edits. |
| Explainable intelligence (§15–17) | Insights are deterministic rules with tunable thresholds at the top of `intelligence.py`. Each carries evidence and a confidence. Health Score dimensions without enough data are *skipped*, not scored zero, and the response states what share of the score is backed by data. Inflation isn't faked. |
| Physical stock counts (§10.6) | A count applies at the end of its day and resets the product's quantity. Missing stock is valued at WAC and reduces net profit as `stock_loss` (not when COGS is already estimated from purchases, which would double count). Surplus is flagged as a probable unrecorded purchase, never booked as profit. Counts are voided, never edited. |
| Roles & permissions | Owner (everything), admin (all data + manages staff/viewers), member (records sales, imports, stock counts; no profit/analytics; never sees the owner's personal withdrawals or expenses), viewer (read-only incl. analytics, e.g. an accountant). One table in `models/enums.py`; routes declare `require(Permission.X)`. |
| Invitations | Shareable link (no email service yet). Only a SHA-256 of the token is stored. Accepting needs the token *and* a login with the invited email. Single use, expires after 7 days, re-inviting replaces the old link. Team changes are written to `audit_events`. |
| Money accuracy | Stored as integer minor units (kobo). The API speaks decimal naira strings. |
| Rate limits (§31-32) | Failed logins are counted per email (10 per 15 min) and per client IP (50 per 15 min); a correct password is refused while the email is locked, and successful logins never count. Invitation preview and accept are limited per IP (30 per 10 min), and invitation creation per user (50 per hour). Counters are fixed windows in the `rate_limit_hits` table, so every worker shares them. Each partner key gets 60 requests a minute across every partner endpoint (`KASU_PARTNER_REQUESTS_PER_MINUTE`). A refusal is a `429` with `Retry-After` and is logged like any other refusal. Behind a reverse proxy, set `KASU_TRUST_FORWARDED_FOR=true` only when the proxy overwrites `X-Forwarded-For`. |
| Consent and purpose-specific access (§31) | Consent is recorded per purpose in an append-only `consent_records` table; the current state of a purpose is its latest record. People: `terms` (accepted at sign-up, not withdrawable), `product_improvement` (optional). Businesses: `lending_assessment`, decided by the owner and written to the audit log. `require_business_consent(db, business_id, purpose)` refuses with `403 consent_required` until that business grants that purpose. Each purpose is checked on its own. The unused `partner_insights` purpose was removed until an endpoint exists. |
| Inflation and real growth (§13) | Real revenue growth is `(1 + nominal) / (1 + inflation) - 1`. Nominal growth is this period's revenue against the previous period, the same comparison the overview makes. Inflation is the change in NBS headline CPI between the two periods' end months. CPI figures are platform reference data (no `business_id`, no row-level security) loaded monthly by `uv run python -m app.jobs.cpi load <YYYY-MM> <index> "<source>" --base <base e.g. 2024=100> --released <YYYY-MM-DD>`; a month can be loaded once. Each figure records its base year and NBS release date. Two months on different bases are never compared (NBS rebased its CPI), so the result is unavailable and says so. Nothing is estimated: a missing month makes the result unavailable and says which month. The health score's inflation dimension (weight 5) is scored from real growth (-20% to +20%) once both months are loaded, and stays skipped with its reason until then. The same `/analytics/inflation` response includes `input_costs`: quantity-weighted purchase unit-cost change vs the previous period (what this business paid), unavailable when no product was bought in both periods. |
| Calendar dates | Default dates and "not in the future" checks use the operating timezone (`KASU_BRIEF_TIMEZONE`, Africa/Lagos) through `local_today()` in `app/core/clock.py`, not the server's clock. Records are stored in UTC. The data-quality window uses the UTC day because it filters on UTC timestamps. One timezone covers the whole deployment; per-business timezones aren't built. |
| Market prices (§14) | Each observed price keeps the four attributes the PRD asks for: the source (name and kind), the location, the time it was observed, and the confidence. The source kind sets the confidence (`published` high, `market_survey` medium, `reported` low). A price older than 14 days is `stale` and its confidence drops to low. Prices are business records: recorded by staff, scoped by tenant, voided with a reason and never edited. KASU doesn't fetch prices from any feed, so nothing is labelled real-time. |
| Partner access (§29.1) | Partners (institutions and software) have no user accounts. An operator creates them and issues an API key, shown once; only its SHA-256 is stored. A business reaches a partner only through a grant for one purpose, which needs the business's own `consent` for that purpose first. Every partner read checks the key, the grant and the live consent, so withdrawing consent cuts access at once. Refusals go to `access_denials` with the partner id; successful reads go to `partner_access`. The health profile is figures only: no names, no transactions, no insights. |
| Row-level security (§32) | Every business-owned table (`businesses` and the 17 tables with `business_id`) has a forced `tenant_isolation` policy in migration `rls`. A row is visible, and can be written, only when its `business_id` equals the request's tenant. `get_business` sets the tenant after membership is checked (`set_tenant`); each transaction carries it to Postgres as a transaction-local setting. With no tenant, the rows are hidden, so a route that forgets its filter gets nothing. The API runs as the `kasu_app` role (not owner, not superuser), so the policies apply. `tests/test_rls.py` fails if a business table lacks a policy. |
| Cross-tenant work (system scope) | Work that legitimately spans businesses runs in `system_scope(db)` or `system_session()` (`app/core/tenancy.py`). Each use is filtered by the user or token it acts for: listing your businesses, your account export and deletion, your notifications, invitation lookup by token and accept, person-level consents, membership checks in `get_business`, the access log, and the jobs (weekly briefs, data quality, set-plan). Keep new uses this narrow. |
| Production configuration | With `KASU_ENV=production`, startup refuses the development JWT secret, a secret shorter than 32 characters, the development database credentials, and a missing `KASU_MIGRATIONS_DATABASE_URL` (the runtime role must differ from the owner), and lists every problem at once. |
| Export and deletion (§31) | A business export is one JSON document with every record, its history and the original uploaded file. Business deletion cascades in the database, removes uploaded files, and leaves a receipt with per-table counts. Account deletion anonymizes the person and keeps the row, so audit history still resolves. Credentials are never exported. |
| Plans and limits (§29) | Five plans (Free, Starter, Growth, Business, Accountant) with their limits in `PLAN_LIMITS` (`services/billing.py`): transactions per calendar month (business timezone; voided entries and replayed offline entries don't count), team seats (members plus pending invitations), and forecasts and anomalies by plan. Going over a limit is a `402` with the plan, the limit and the current usage, and the import commit checks its rows before writing any. A trial gives Growth for 14 days, once per business, from Free. The limits are proposals: the PRD gives prices and target customers, not limits. Payments aren't wired, so a plan changes through the operator command `uv run python -m app.jobs.set_plan <business_id> <free\|starter\|growth\|business\|accountant>`. |

## API overview (`/v1`)

- `POST /auth/register`, `POST /auth/login`, `POST /auth/refresh`, `GET /auth/me`
- `POST/GET /businesses`, `GET/PATCH /businesses/{id}`
- Team: `GET /businesses/{id}/members`, `PATCH|DELETE .../members/{uid}`,
  `POST .../transfer-ownership`, `POST|GET .../invitations`, `POST .../invitations/{iid}/revoke`,
  `GET .../audit-log`, `GET .../me/access`; invitee side: `POST /invitations/preview`,
  `POST /invitations/accept`
- `GET /businesses/{id}/products`, `PATCH .../products/{pid}`, `POST .../products/{pid}/aliases`,
  `GET|POST .../products/{pid}/units` (pack sizes -> canonical unit)
- Transactions: `POST/GET /businesses/{id}/transactions`, `GET/PATCH .../{tid}`,
  `POST .../{tid}/confirm`, `POST .../{tid}/void`, `GET .../{tid}/history`.
  `PATCH` cancels the live row with a reversing entry and returns the replacement.
  The original id still resolves to that live row.
- Imports: `POST /businesses/{id}/imports` (multipart file: CSV, Excel or PDF), `GET .../imports/{iid}`,
  `PUT .../{iid}/mapping`, `PATCH .../{iid}/rows/{rid}`, `POST .../{iid}/commit`
- Text capture: `POST /businesses/{id}/capture/text` (`{"text": "sold 5 bags rice 45k to Mama
  Ngozi"}`) returns a draft transaction: each field with its value, confidence and source text,
  the `missing` required fields, the `flagged` fields to check, and a `transaction` payload for
  `POST /transactions`. Nothing is saved. English only.
- Consent: `GET /auth/me/consents`, `PUT /auth/me/consents/{purpose}` (`{"granted": bool}`);
  `GET /businesses/{id}/consents`, `PUT .../consents/{purpose}` (owner only). Each returns the
  current decision per purpose and the full history, newest first.
- Data rights (see [Data export and deletion](#data-export-and-deletion-prd-31)):
  `GET /businesses/{id}/export` and `DELETE /businesses/{id}` (owner), `GET /auth/me/export`
  and `DELETE /auth/me`
- Analytics: `GET /businesses/{id}/analytics/overview|trends|products|expenses|customers?start=&end=`,
  `GET .../analytics/inventory?as_of=&window_days=`, `GET .../analytics/sales-mix?start=&end=`
  (sales by channel, location, hour and weekday), `GET .../analytics/anomalies?start=&end=`
  (sales and expense categories far from the business's own last six months; each flag has
  evidence and confidence, and thin history returns `not_enough_history` instead of guesses),
  `GET .../analytics/forecast?as_of=&horizon_months=` (revenue trend as a labelled range for the
  next 1-6 months, and stock run-out dates per product; each part declines with a reason when
  the history is too thin or too erratic)
- Stock counts: `POST /businesses/{id}/stock-counts` (several products at once),
  `GET .../stock-counts`, `POST .../stock-counts/{cid}/void`
- Market prices (PRD §14): `POST /businesses/{id}/market-prices` (a price with its `source`,
  `source_kind` (`published`, `market_survey` or `reported`), `location`, `unit` and `observed_at`),
  `GET .../market-prices` (filters: `product_id`, `location`, `include_voided`),
  `GET .../market-prices/latest` (newest per product and location), `POST .../market-prices/{id}/void`.
  Each price has its `confidence` (set by the source kind) and `freshness` (`stale` after 14 days,
  which drops its confidence to low). KASU fetches no prices itself; every response says the figures
  are as observed by their source, never live.
- Plan: `GET /businesses/{id}/plan` (the stored and effective plan, trial, limits and current
  usage), `POST .../plan/trial` (owner only; starts the 14-day Growth trial, `201`)
- Partner grants (owner only): `GET|POST /businesses/{id}/partner-grants` (`{"partner_id",
  "purpose"}`), `DELETE .../partner-grants/{gid}`, `GET .../partner-access` (who read this
  business's data, newest first)
- Partner reads (API key, `Authorization: Bearer kasu_pk_...`, see
  [Partner access](#partner-access-prd-291)): `GET /partner/businesses`,
  `GET /partner/businesses/{id}/health-profile?start=&end=`
- Inflation (PRD §13): `GET /businesses/{id}/analytics/inflation?start=&end=`: this period's
  revenue growth in naira, the CPI change between the two periods' end months, and real growth.
  When a month's CPI figure isn't loaded, `available` is false and `reason` names the month
  (for example "No NBS headline CPI figure is loaded for Sep 2026.").
- Intelligence: `GET /businesses/{id}/insights`, `GET .../health-score`, `GET .../dashboard`
  (all `?start=&end=`), `GET .../brief?week_ending=`
- Questions: `POST /businesses/{id}/questions` (`{"question", "start", "end"}`). Answers come
  only from computed ledger figures. The reply has what happened, why, evidence, confidence,
  what to do, and the metric sources used. Questions the records cannot support return
  `not_enough_data`. The default period is the last 30 days.
- Settings: `GET|POST /businesses/{id}/expense-categories`, `DELETE .../expense-categories/{cid}`
  (owner; a category in use cannot be removed), `GET|PUT /businesses/{id}/alert-settings`
  (`low_stock_days`, `spending_increase_pct`, `personal_use_pct`; owner updates). Inventory and
  insights use these thresholds.

## Data export and deletion (PRD §31)

**Export.** `GET /v1/businesses/{id}/export` (owner only) returns one JSON file. Account export:
`GET /v1/auth/me/export`. Both download as an attachment. Money is in kobo (`amount_minor`),
timestamps are ISO 8601 UTC, and every document states its `format` and `format_version`.

Business export (`format: "kasu.business-export"`, `format_version: 1`):

| Key | Contents |
| --- | --- |
| `business` | The business record. |
| `members` | Each member's user id, email, name, role and join time. |
| `transactions` | Every transaction, each with `events`: its full history (created, corrected, confirmed, voided), oldest first. |
| `imports` | Every import batch with its `rows` (staged values, issues, confidence) and `source_file`: the original upload as `content_base64`, with `sha256` and `filename`. `available: false` if the file is no longer on disk. |
| `invitations`, `audit_events`, `access_denials` | Team history and the security log for this business. |
| `products`, `product_units`, `product_aliases`, `counterparties`, `expense_categories` | Business memory, including categories added in settings. Alert thresholds are on the business record. |
| `stock_counts`, `market_prices`, `weekly_briefs`, `notifications` | Stock counts, market prices, briefs and in-app notifications. |
| `consent_records` | Every consent decision for the business, with its policy version and who decided it. |
| `record_counts` | How many of each record the file holds. |

Account export (`format: "kasu.user-export"`, `format_version: 1`): `account`, `memberships`
(business id, name, role), `notifications`, `access_denials`, `audit_events` that name you, and
`consent_records`: every decision you made, including any you made as a business owner.
Records you entered for a business are in that business's export, and the account export says so.

Never exported: password hashes and invitation token hashes. They are credentials, not data.

**Business deletion.** `DELETE /v1/businesses/{id}` with `{"confirm_name": "<exact name>"}`
(owner only). Removes the business, its records and audit events (database cascade) and its
uploaded files. Returns a receipt. Export first: this cannot be undone.

**Account deletion.** `DELETE /v1/auth/me` with `{"password": "..."}`. Refused with `409` while you
own a business, listing those businesses: hand over ownership or delete them first. On success the
account is anonymized: the email, name and phone are replaced, the password is unusable and the
account is inactive. Memberships and notifications are removed. The row stays, so audit entries
still point at an anonymous person, and the email can be registered again.

**Receipts.** Every deletion writes a `deletion_receipts` row: subject (`business` or `user`),
subject id, who asked, when, and the count of each removed record type. It holds no personal data.
The access log (`access_denials`) is kept after a business is deleted, because it is the security
record (KASU-002) and it holds no business name.

## Partner access (PRD §29.1)

Partners are institutions (`institution`) or software (`software`). They have no login. An
operator creates each one and issues its key:

```bash
uv run python -m app.jobs.partners create "Example Bank" institution   # prints the key once
uv run python -m app.jobs.partners new-key <partner_id>                  # another key
uv run python -m app.jobs.partners suspend <partner_id>                  # every key stops working
```

**Granting.** A business first consents to a purpose (`PUT /businesses/{id}/consents/lending_assessment`
with `{"granted": true}`), then the owner grants a partner that purpose
(`POST /businesses/{id}/partner-grants`). A grant can't exist without the consent behind it.
Revoking a grant is `DELETE .../partner-grants/{gid}`. Withdrawing the consent also cuts access,
even while the grant is still listed.

**Reading.** Every request is checked for a valid, active key, an active grant for the purpose, and
the business's current consent. `GET /v1/partner/businesses` lists the businesses that granted the
partner access, with `access_allowed` for each. `GET /v1/partner/businesses/{id}/health-profile`
returns the Business Health Profile (`format: "kasu.health-profile"`, `format_version: 1`). It
defaults to the last 90 days and takes at most 366. Its `health` section has the health score's
dimensions, each with its score, basis and explanation.

| Refusal | Status | `reason` |
| --- | --- | --- |
| No key, or a key that is unknown, revoked or suspended | 401 | `invalid_partner_key` |
| No active grant for this partner and purpose | 403 | `not_granted` |
| The business has withdrawn the consent | 403 | `consent_required` |

Every refusal is written to `access_denials` with `details.partner_id`. Every successful read is
written to `partner_access` (partner, business, purpose, endpoint, time). The business sees its own
log at `GET /businesses/{id}/partner-access`. Listing calls have no business and only appear in
the partner's own history.

**Minimisation.** The profile holds the business's name, sector, country and currency, and the
figures. It has no customer, product or debtor names, no transaction details and no insights,
because insight evidence can name people. The note in the document says it supports the
institution's own assessment and doesn't replace it.

**Limits.** Each partner key gets 60 requests a minute across every partner endpoint
(`KASU_PARTNER_REQUESTS_PER_MINUTE`). Refused requests count too, and a refusal is logged with the
partner id.

**Not yet.** Partner access logs are kept after a business is deleted, like `access_denials`
(KASU-002), and the retention period still needs confirming.

## Not built yet

- OCR for scanned PDFs (a PDF with no selectable text is refused with a reason)
- AI layer: LLM extraction for images/receipts/voice/text and the AI Business Analyst
- Background worker for long-running extraction (CSV, Excel and PDF parse inline for now)
- S3-compatible object storage (uploads go to local disk via `services/storage.py`)
- Payments: no provider is wired, so plan changes are operator actions (see Plans and limits)
- Phone/OTP login, email verification and invite emails
- Partner self-service key management
