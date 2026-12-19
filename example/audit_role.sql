-- Query audit log (audit FEAT-1): the schema, the table, and an INSERT-only
-- role the API writes it as. Idempotent: safe to re-run, also rotates the
-- password.
--
-- Run as the database owner (or a superuser):
--
--   psql "<admin connection>" \
--     -v audit_user=ai_bi_audit_writer \
--     -v audit_password='<strong password>' \
--     -v db_name=ai_bi_db \
--     [-v audit_schema=audit] \
--     [-v ro_user=ai_bi_readonly] \
--     -f example/audit_role.sql
--
-- Then point the API at it:
--   AUDIT_DATABASE_URL=postgresql+psycopg2://ai_bi_audit_writer:<pw>@host/ai_bi_db
--   AUDIT_SCHEMA=audit   (if you changed it)
--
-- What each role can do:
--   :audit_user  INSERT into :audit_schema.query_log, nothing else. It
--                can't read, change or delete what it wrote.
--   :ro_user     (the query role) no access to :audit_schema at all.
--   owner        everything: read the log, prune it, grant reporting.
--
-- Read it as the owner, or grant a reporting role SELECT:
--   GRANT USAGE ON SCHEMA audit TO reporting;
--   GRANT SELECT ON audit.query_log TO reporting;
--
-- The table's columns must match agentic_data_analyst/services/audit.py
-- (tests/test_controls.py checks the names).

\set ON_ERROR_STOP on

\if :{?audit_schema}
\else
    \set audit_schema audit
\endif

CREATE SCHEMA IF NOT EXISTS :"audit_schema";
REVOKE ALL ON SCHEMA :"audit_schema" FROM PUBLIC;

CREATE TABLE IF NOT EXISTS :"audit_schema".query_log (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  created_at timestamptz NOT NULL,
  request_id varchar(64) NOT NULL,
  client_id varchar(64) NOT NULL,
  endpoint varchar(16) NOT NULL,
  source varchar(8) NOT NULL,
  outcome varchar(40) NOT NULL,
  question_sha256 varchar(16),
  question_length integer,
  question text,
  sql text,
  attempts integer NOT NULL,
  row_count integer,
  truncated boolean,
  latency_ms integer NOT NULL,
  input_tokens integer NOT NULL,
  output_tokens integer NOT NULL,
  sql_model varchar(100) NOT NULL
);

-- Added in 1.5 (analysis runs): which run and step made the query. ADD
-- COLUMN IF NOT EXISTS upgrades a log created by an earlier version.
ALTER TABLE :"audit_schema".query_log ADD COLUMN IF NOT EXISTS run_id varchar(36);
ALTER TABLE :"audit_schema".query_log ADD COLUMN IF NOT EXISTS step_id varchar(16);

CREATE INDEX IF NOT EXISTS query_log_created_at_idx
  ON :"audit_schema".query_log (created_at);
CREATE INDEX IF NOT EXISTS query_log_client_created_idx
  ON :"audit_schema".query_log (client_id, created_at);
CREATE INDEX IF NOT EXISTS query_log_run_idx
  ON :"audit_schema".query_log (run_id) WHERE run_id IS NOT NULL;

SELECT format('CREATE ROLE %I LOGIN', :'audit_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'audit_user')
\gexec

ALTER ROLE :"audit_user" WITH
    LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    NOINHERIT PASSWORD :'audit_password';
ALTER ROLE :"audit_user" SET statement_timeout = '5s';

GRANT CONNECT ON DATABASE :"db_name" TO :"audit_user";
GRANT USAGE ON SCHEMA :"audit_schema" TO :"audit_user";
-- INSERT only. With GENERATED ALWAYS identity no sequence grant is needed.
REVOKE ALL ON :"audit_schema".query_log FROM :"audit_user";
GRANT INSERT ON :"audit_schema".query_log TO :"audit_user";

-- The query role must not see the audit schema (it has no grant; make the
-- refusal explicit in case someone granted it).
\if :{?ro_user}
    REVOKE ALL ON SCHEMA :"audit_schema" FROM :"ro_user";
\endif
