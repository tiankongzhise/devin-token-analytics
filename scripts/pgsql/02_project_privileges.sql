-- Devin Token Analytics PostgreSQL project-schema privileges.
--
-- Manual execution only. This file is not read or executed by the application.
-- Run it with psql while connected to the project database, normally as a
-- PostgreSQL superuser after scripts/pgsql/01_cluster_init.sql.
--
-- Scope policy:
--   * positive authorization only;
--   * no permission cleanup or revocation pass;
--   * only the project schema and project roles are touched;
--   * application tables are created later by the migration-capable project
--     account, not by executing this file from the application.
--
-- Optional object-name variables with project defaults:
--   db_name, schema_name, admin_user, app_user, readonly_user

\set ON_ERROR_STOP on

\if :{?db_name}
\else
  \set db_name devin_token_analytics
\endif

\if :{?schema_name}
\else
  \set schema_name devin_tokens
\endif

\if :{?admin_user}
\else
  \set admin_user devin_token_admin
\endif

\if :{?app_user}
\else
  \set app_user devin_token_app
\endif

\if :{?readonly_user}
\else
  \set readonly_user devin_token_readonly
\endif

SELECT current_database() = :'db_name' AS expected_database
\gset

\if :expected_database
\else
  \warn 'wrong database: connect to the project database before running this script'
  \quit
\endif

-- The project database is dedicated to this project, so this fixed schema is
-- project-owned content. New schemas are owned by the migration/admin account;
-- if the schema already exists, this statement leaves its ownership unchanged.
CREATE SCHEMA IF NOT EXISTS :"schema_name" AUTHORIZATION :"admin_user";

-- Schema-level positive grants. The runtime and read-only roles receive usage
-- only; they cannot create or alter objects in the schema.
GRANT CREATE, USAGE ON SCHEMA :"schema_name" TO :"admin_user";
GRANT USAGE ON SCHEMA :"schema_name" TO :"app_user";
GRANT USAGE ON SCHEMA :"schema_name" TO :"readonly_user";

-- Grants for objects that may already exist when this script is rerun. On a
-- fresh database these statements are intentionally no-ops until migration
-- creates the tables and sequence.
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA :"schema_name" TO :"admin_user";
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA :"schema_name" TO :"admin_user";

GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA :"schema_name" TO :"app_user";
GRANT USAGE ON ALL SEQUENCES IN SCHEMA :"schema_name" TO :"app_user";

GRANT SELECT ON ALL TABLES IN SCHEMA :"schema_name" TO :"readonly_user";

-- Grants for future objects created by the migration/admin account. Runtime
-- synchronization requires SELECT/INSERT/UPDATE on replicated fact tables and
-- sequence usage for nextval(); the synchronization protocol does not delete.
ALTER DEFAULT PRIVILEGES FOR ROLE :"admin_user" IN SCHEMA :"schema_name"
  GRANT SELECT, INSERT, UPDATE ON TABLES TO :"app_user";

ALTER DEFAULT PRIVILEGES FOR ROLE :"admin_user" IN SCHEMA :"schema_name"
  GRANT USAGE ON SEQUENCES TO :"app_user";

ALTER DEFAULT PRIVILEGES FOR ROLE :"admin_user" IN SCHEMA :"schema_name"
  GRANT SELECT ON TABLES TO :"readonly_user";

\echo 'Devin Token Analytics project-schema privileges completed.'
\echo 'Next: run one schema migration with the admin DSN and --pg-manage-schema, then use the app DSN for normal synchronization.'
