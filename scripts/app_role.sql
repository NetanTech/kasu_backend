-- The runtime role the API and jobs connect as (KASU_DATABASE_URL). Row-level security only
-- applies to roles that are neither superusers, nor BYPASSRLS, nor the owner of the tables.
--
-- Run as the owner (the role that runs migrations), after `alembic upgrade head`:
--   psql "$KASU_MIGRATIONS_DATABASE_URL" -f scripts/app_role.sql
--
-- Then give the role a password for production (not stored in this file):
--   ALTER ROLE kasu_app LOGIN PASSWORD '...';
--
-- Safe to re-run.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kasu_app') THEN
        CREATE ROLE kasu_app NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO kasu_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO kasu_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO kasu_app;

-- Tables and sequences created by later migrations get the same grants.
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO kasu_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO kasu_app;
