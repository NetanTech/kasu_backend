from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KASU_", env_file=".env", extra="ignore")

    env: str = "development"
    # The runtime role the API and jobs connect as. It must not own the tables or be a superuser,
    # or row-level security does not apply (see scripts/app_role.sql).
    database_url: str = "postgresql+psycopg://kasu:kasu@127.0.0.1:5432/kasu"
    # The owner role, used only by Alembic migrations. Defaults to database_url in development.
    migrations_database_url: str | None = None
    test_database_url: str = "postgresql+psycopg://kasu:kasu@127.0.0.1:5432/kasu_test"

    jwt_secret: str = "dev-insecure-secret-change-me-before-deploying"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 30
    refresh_token_days: int = 30

    upload_dir: Path = Path("./var/uploads")
    max_upload_mb: int = 20

    default_currency: str = "NGN"

    # Frontend base URL used to build shareable invite links: {app_url}/invite/{token}
    app_url: str = "http://localhost:3000"
    invite_days: int = 7

    # Weekly briefs: weeks run Monday-Sunday in this timezone; businesses with no activity
    # for this many days stop getting them.
    brief_timezone: str = "Africa/Lagos"
    brief_active_days: int = 60

    # Rate limits (see app/services/ratelimit.py). Failed logins count per email and per IP;
    # invitation preview/accept count every attempt per IP; invitation creation per user.
    login_failures_per_email: int = 10  # per 15 minutes
    login_failures_per_ip: int = 50  # per 15 minutes
    invite_public_attempts_per_ip: int = 30  # per 10 minutes
    invite_creates_per_user: int = 50  # per hour
    partner_requests_per_minute: int = 60  # per partner key, every endpoint (PRD §29.1)
    # Behind a reverse proxy, the client IP is the first X-Forwarded-For entry. Enable this only
    # when the proxy overwrites that header, or clients can pick their own IP.
    trust_forwarded_for: bool = False

    @property
    def is_production(self) -> bool:
        return self.env == "production"


DEV_JWT_SECRET_PREFIX = "dev-"
DEV_DATABASE_URL = Settings.model_fields["database_url"].default


def production_problems(settings: Settings) -> list[str]:
    """Everything that must be fixed before this runs in production. Empty when it's fine."""
    if not settings.is_production:
        return []
    problems = []
    if settings.jwt_secret.startswith(DEV_JWT_SECRET_PREFIX):
        problems.append("KASU_JWT_SECRET is the development default")
    elif len(settings.jwt_secret) < 32:
        problems.append("KASU_JWT_SECRET must be at least 32 characters")
    if settings.database_url == DEV_DATABASE_URL:
        problems.append("KASU_DATABASE_URL still has the development default credentials")
    if not settings.migrations_database_url:
        problems.append(
            "KASU_MIGRATIONS_DATABASE_URL is not set: migrations need the owner role, and the "
            "app must connect as a separate role so row-level security applies"
        )
    return problems


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    problems = production_problems(settings)
    if problems:
        raise RuntimeError("Refusing to start in production: " + "; ".join(problems))
    return settings
