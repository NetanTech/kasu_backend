from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.routes import (
    analytics,
    auth,
    billing,
    briefs,
    businesses,
    capture,
    consent,
    imports,
    market_prices,
    partners,
    questions,
    stock,
    sync,
    team,
    transactions,
)
from app.api.routes import (
    settings as settings_routes,
)
from app.core.config import get_settings
from app.core.db import engine
from app.services.security import AccessDenied, record_denial

settings = get_settings()

app = FastAPI(
    title="KASU API",
    version="0.1.0",
    description="AI business intelligence for African businesses.",
)

# Browser clients (Next.js on localhost:3000) talk to this API directly.
_origins = {settings.app_url.rstrip("/"), "http://localhost:3000", "http://127.0.0.1:3000"}
app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(_origins),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for module in (
    auth,
    businesses,
    team,
    transactions,
    imports,
    stock,
    market_prices,
    analytics,
    capture,
    billing,
    sync,
    questions,
    settings_routes,
):
    app.include_router(module.router, prefix="/v1")
app.include_router(consent.router, prefix="/v1")
app.include_router(consent.business_router, prefix="/v1")
app.include_router(analytics.intel_router, prefix="/v1")
app.include_router(team.public_router, prefix="/v1")
app.include_router(briefs.router, prefix="/v1")
app.include_router(briefs.notifications_router, prefix="/v1")
app.include_router(partners.router, prefix="/v1")
app.include_router(partners.access_router, prefix="/v1")
app.include_router(partners.partner_router, prefix="/v1")


@app.exception_handler(AccessDenied)
async def access_denied(request: Request, exc: AccessDenied):
    """Refuse with the usual error body, and keep a record of the attempt (KASU-002)."""
    await run_in_threadpool(record_denial, request, exc)
    return await http_exception_handler(request, exc)


@app.get("/health", tags=["meta"])
def health() -> dict:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}
