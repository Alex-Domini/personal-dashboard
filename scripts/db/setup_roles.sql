\set ON_ERROR_STOP on

-- Transaction sampling is decided when BEGIN starts the transaction.
SET log_transaction_sample_rate = 0;
BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_migrator') THEN
        CREATE ROLE dashboard_migrator WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_app') THEN
        CREATE ROLE dashboard_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
END;
$$;

ALTER ROLE dashboard_migrator WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

ALTER ROLE dashboard_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

REVOKE ALL ON DATABASE dashboard FROM PUBLIC;
REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC, dashboard_app, dashboard_migrator;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

DO $$
BEGIN
    IF has_database_privilege('dashboard_app', 'postgres', 'CONNECT')
        OR has_database_privilege('dashboard_app', 'template1', 'CONNECT')
        OR has_database_privilege('dashboard_migrator', 'postgres', 'CONNECT')
        OR has_database_privilege('dashboard_migrator', 'template1', 'CONNECT') THEN
        RAISE EXCEPTION 'Restricted roles retain access to a maintenance database';
    END IF;
END;
$$;

GRANT CONNECT ON DATABASE dashboard TO dashboard_migrator;
GRANT CONNECT ON DATABASE dashboard TO dashboard_app;

GRANT USAGE, CREATE ON SCHEMA public TO dashboard_migrator;
GRANT USAGE ON SCHEMA public TO dashboard_app;

CREATE SCHEMA IF NOT EXISTS dashboard_migrations AUTHORIZATION dashboard_migrator;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_namespace
        WHERE nspname = 'dashboard_migrations'
          AND nspowner = 'dashboard_migrator'::regrole
    ) THEN
        RAISE EXCEPTION 'Unexpected owner of the migration schema';
    END IF;
END;
$$;

REVOKE ALL ON SCHEMA dashboard_migrations FROM PUBLIC, dashboard_app;

ALTER DEFAULT PRIVILEGES FOR ROLE dashboard_migrator IN SCHEMA public
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO dashboard_app;

ALTER DEFAULT PRIVILEGES FOR ROLE dashboard_migrator IN SCHEMA public
GRANT USAGE ON SEQUENCES TO dashboard_app;

SET LOCAL password_encryption = 'scram-sha-256';

-- psql sends the generated verifier in the password change statement.
-- Keep statement text out of standard PostgreSQL logs for this transaction tail.
SET LOCAL log_statement = 'none';
SET LOCAL log_min_duration_statement = -1;
SET LOCAL log_min_duration_sample = -1;
SET LOCAL log_min_error_statement = 'panic';

\password dashboard_migrator
\password dashboard_app

COMMIT;
\echo Role setup committed.
