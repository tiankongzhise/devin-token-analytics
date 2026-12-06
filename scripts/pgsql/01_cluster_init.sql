-- Devin Token Analytics PostgreSQL cluster-side initialization.
--
-- Manual execution only. This file is not read or executed by the application.
-- Run it with psql while connected to a maintenance database such as "postgres"
-- as a PostgreSQL superuser, or as a role explicitly allowed to create roles
-- and databases.
--
-- Scope policy:
--   * positive authorization only;
--   * no permission cleanup or revocation pass;
--   * only this project's database and login roles are touched;
--   * other databases are never opened or modified by this script.
--
-- Required secret-bearing psql variables:
--   admin_password, app_password, readonly_password
-- Optional object-name variables with project defaults:
--   db_name, admin_user, app_user, readonly_user
--
-- Example variable names/values are documented in docs/POSTGRESQL_SETUP.md.
-- Do not commit real passwords.

\set ON_ERROR_STOP on

\if :{?db_name}
\else
  \set db_name devin_token_analytics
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

\if :{?admin_password}
\else
  \warn 'missing required psql variable: admin_password'
  \quit
\endif

\if :{?app_password}
\else
  \warn 'missing required psql variable: app_password'
  \quit
\endif

\if :{?readonly_password}
\else
  \warn 'missing required psql variable: readonly_password'
  \quit
\endif

SELECT length(:'admin_password') > 0 AS admin_password_nonempty,
       length(:'app_password') > 0 AS app_password_nonempty,
       length(:'readonly_password') > 0 AS readonly_password_nonempty
\gset

\if :admin_password_nonempty
\else
  \warn 'admin_password must not be empty'
  \quit
\endif

\if :app_password_nonempty
\else
  \warn 'app_password must not be empty'
  \quit
\endif

\if :readonly_password_nonempty
\else
  \warn 'readonly_password must not be empty'
  \quit
\endif

-- Create the three project login roles when missing. Existing roles are left
-- unchanged; in particular, this script does not rotate existing passwords.
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'admin_user', :'admin_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'admin_user')
\gexec

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'app_user', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'readonly_user', :'readonly_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'readonly_user')
\gexec

-- PostgreSQL has no CREATE DATABASE IF NOT EXISTS. psql executes this generated
-- statement only when the project database is absent. CREATE DATABASE cannot run
-- inside a transaction or DO block, so the conditional psql step is intentional.
SELECT format('CREATE DATABASE %I WITH OWNER = %I TEMPLATE = template0', :'db_name', :'admin_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'db_name')
\gexec

-- Positive connect authorization for the project database. This script does
-- not alter the default PUBLIC privileges of this or any other database.
GRANT CONNECT ON DATABASE :"db_name" TO :"admin_user", :"app_user", :"readonly_user";

\echo 'Devin Token Analytics cluster-side initialization completed.'
\echo 'Next: connect to the project database and run scripts/pgsql/02_project_privileges.sql.'
