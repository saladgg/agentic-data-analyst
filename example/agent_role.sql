-- Analysis run state (agent backlog RUN-2, decision D-3): the agent
-- schema and the role the API and the worker use for it. Idempotent: safe
-- to re-run, also rotates the password.
--
-- Run as the database owner (or a superuser), BEFORE the migrations:
--
--   psql "<admin connection>" \
--     -v agent_user=ai_bi_agent \
--     -v agent_password='<strong password>' \
--     -v db_name=ai_bi_db \
--     -v owner_role=<the role that runs the migrations> \
--     [-v agent_schema=agent] \
--     [-v ro_user=ai_bi_readonly] \
--     -f example/agent_role.sql
--
-- Then, as owner_role:
--   AGENT_MIGRATION_DATABASE_URL=postgresql+psycopg2://<owner>@host/ai_bi_db \
--     python -m agentic_data_analyst.agent.migrate upgrade
-- And point the API and the worker at the role:
--   AGENT_DATABASE_URL=postgresql+psycopg2://ai_bi_agent:<pw>@host/ai_bi_db
--
-- What each role can do:
--   :agent_user  read and write rows in :agent_schema (runs, steps,
--                events), nothing else: no DDL, no business tables, no
--                audit log. It may delete finished runs, whole, and no
--                other row. The startup check refuses to boot otherwise.
--   :ro_user     (the query role) no access to :agent_schema.
--   owner_role   owns the tables (creates them through the migrations).

\set ON_ERROR_STOP on

\if :{?agent_schema}
\else
    \set agent_schema agent
\endif

CREATE SCHEMA IF NOT EXISTS :"agent_schema" AUTHORIZATION :"owner_role";
REVOKE ALL ON SCHEMA :"agent_schema" FROM PUBLIC;

SELECT format('CREATE ROLE %I LOGIN', :'agent_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'agent_user')
\gexec

ALTER ROLE :"agent_user" WITH
    LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    NOINHERIT PASSWORD :'agent_password';
ALTER ROLE :"agent_user" SET statement_timeout = '5s';
ALTER ROLE :"agent_user" SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE :"agent_user" SET search_path = :"agent_schema";

GRANT CONNECT ON DATABASE :"db_name" TO :"agent_user";
GRANT USAGE ON SCHEMA :"agent_schema" TO :"agent_user";

-- Row access to the tables the migrations create, now and later. DELETE
-- only on runs (below): a finished run can be deleted whole (RELY-4), and
-- its rows elsewhere go with it, as the owner. TRUNCATE, REFERENCES and
-- TRIGGER are never granted.
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA :"agent_schema" TO :"agent_user";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA :"agent_schema" TO :"agent_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA :"agent_schema"
    GRANT SELECT, INSERT, UPDATE ON TABLES TO :"agent_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA :"agent_schema"
    GRANT USAGE, SELECT ON SEQUENCES TO :"agent_user";

-- Migration 0006 grants this too, to the roles that exist by then.
SELECT format('GRANT DELETE ON %I.runs TO %I', :'agent_schema', :'agent_user')
WHERE to_regclass(format('%I.runs', :'agent_schema')) IS NOT NULL
\gexec

-- The agent role must not reach business data or the audit log, even if a
-- broad grant was made to PUBLIC or to it earlier.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM :"agent_user";
REVOKE USAGE ON SCHEMA public FROM :"agent_user";

-- The query role must not see run state.
\if :{?ro_user}
    REVOKE ALL ON SCHEMA :"agent_schema" FROM :"ro_user";
\endif
