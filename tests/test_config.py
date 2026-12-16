"""Item 16: production refuses to start with development defaults, a weak secret, or a runtime
connection that is the table owner (row-level security would not apply)."""

from app.core.config import DEV_DATABASE_URL, Settings, production_problems

DEV_SECRET = "dev-insecure-secret-change-me-before-deploying"
STRONG_DB = "postgresql+psycopg://kasu_app:a-long-random-password@db.internal:5432/kasu"
OWNER_DB = "postgresql+psycopg://kasu:another-long-random-password@db.internal:5432/kasu"


def test_production_refuses_both_development_defaults():
    problems = production_problems(
        Settings(
            env="production",
            jwt_secret=DEV_SECRET,
            database_url=DEV_DATABASE_URL,
            migrations_database_url=OWNER_DB,
        )
    )
    assert len(problems) == 2
    assert any("JWT_SECRET" in p for p in problems)
    assert any("DATABASE_URL" in p for p in problems)


def test_production_refuses_a_short_secret():
    problems = production_problems(
        Settings(
            env="production",
            jwt_secret="x" * 20,
            database_url=STRONG_DB,
            migrations_database_url=OWNER_DB,
        )
    )
    assert problems == ["KASU_JWT_SECRET must be at least 32 characters"]


def test_production_needs_a_separate_migrations_role():
    problems = production_problems(
        Settings(
            env="production",
            jwt_secret="x" * 40,
            database_url=STRONG_DB,
            migrations_database_url=None,  # explicit: the test env sets it
        )
    )
    assert len(problems) == 1
    assert "MIGRATIONS_DATABASE_URL" in problems[0]


def test_production_accepts_a_strong_configuration():
    assert (
        production_problems(
            Settings(
                env="production",
                jwt_secret="x" * 40,
                database_url=STRONG_DB,
                migrations_database_url=OWNER_DB,
            )
        )
        == []
    )


def test_development_is_not_checked():
    assert production_problems(Settings(env="development", jwt_secret=DEV_SECRET)) == []
