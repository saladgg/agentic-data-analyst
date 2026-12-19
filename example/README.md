# Example Setup

Quick-start helpers for bringing up a working PostgreSQL environment for the
`agentic-data-analyst` service. Use these to seed a database the API can query
during local development or demos.

## Contents

| File | Purpose |
|------|---------|
| [readonly_role.sql](readonly_role.sql) | Create/rotate the **read-only** role the API connects as. Works on any Postgres; run with `psql -v ... -f`. |
| [initdb/10_readonly_role.sh](initdb/10_readonly_role.sh) | Runs `readonly_role.sql` automatically on first start of the compose Postgres. |
| [audit_role.sql](audit_role.sql) | Create the `audit` schema, the `query_log` table and the **INSERT-only** role the API writes the query audit log as. Idempotent; run with `psql -v ... -f`. |
| [initdb/20_audit_role.sh](initdb/20_audit_role.sh) | Runs `audit_role.sql` automatically on first start of the compose Postgres. |
| [agent_role.sql](agent_role.sql) | Create the `agent` schema and the role analysis runs are stored as. Idempotent; run before `make migrate`. |
| [initdb/30_agent_role.sh](initdb/30_agent_role.sh) | Runs `agent_role.sql` automatically on first start of the compose Postgres. |
| [access_policy.toml](access_policy.toml) | An example `ACCESS_POLICY_FILE`: per-client tables, redacted columns and row filters. |
| [monitoring/](monitoring) | A Grafana dashboard and Prometheus alert rules for analysis runs (`aibi.agent.*`). |
| [db_user_setup.py](db_user_setup.py) | Create the database, an owner role, and the read-only role on a **host-installed** Postgres (uses `sudo -u postgres psql`). |

## Four roles, on purpose

The API runs LLM-generated SQL, so it must never connect as a role that can
write (audit SEC-2, see [`docs/todos/01_general_audit.md`](../docs/todos/01_general_audit.md)):

| Role | Used by | Can |
|------|---------|-----|
| owner (`test_user` in compose, `ai_bi_owner` on host) | seeding scripts, migrations | create and write tables |
| `ai_bi_readonly` | the API (`DATABASE_URL`) | `SELECT` only; read-only transactions by default; 5 s statement timeout. No access to the `audit` schema |
| `ai_bi_audit_writer` | the API's audit log (`AUDIT_DATABASE_URL`) | `INSERT` into `audit.query_log`, nothing else: it can't read, change or delete what it wrote |
| `ai_bi_agent` | the API and the worker, for analysis runs (`AGENT_DATABASE_URL`) | Read and write rows in the `agent` schema, and delete finished runs whole. No DDL, no business tables, no audit log |

Read the audit log as the owner, or grant a reporting role `SELECT` on
`audit.query_log` (see the header of `audit_role.sql`).

Outside `ENV=development` the API **refuses to start** if `DATABASE_URL`'s
role is a superuser or can create roles/databases or bypass RLS. The API
and the worker also refuse to start if the agent role can reach more than
the `agent` schema. The owner runs the migrations (`make migrate`, with
`AGENT_MIGRATION_DATABASE_URL`).

## Which script do I need?

- **Postgres in Docker (`make docker-up`)** → skip `db_user_setup.py`. The
  `postgres` service in [docker-compose.yml](../docker-compose.yml) creates
  `test_user` (owner), the `ai_bi_db` database and, on **first start with an
  empty volume**, the `ai_bi_readonly` / `readonly_pwd` role, the `ai_bi_audit_writer` /
  `audit_pwd` audit role and the `ai_bi_agent` / `agent_pwd` agent role; the
  `migrate` service then creates the agent tables. Point the API at
  `ai_bi_readonly` and load sample data with `make demo-data` (which uses
  the owner).

  Already had a `postgres_data` volume before this change? The init script
  won't re-run; either `make docker-down` (wipes the volume) or create the
  roles by hand:

  ```bash
  docker exec -i ai_bi_postgres psql -U test_user -d ai_bi_db \
    -v ro_user=ai_bi_readonly -v ro_password=readonly_pwd \
    -v db_name=ai_bi_db -v owner_role=test_user < example/readonly_role.sql
  docker exec -i ai_bi_postgres psql -U test_user -d ai_bi_db \
    -v audit_user=ai_bi_audit_writer -v audit_password=audit_pwd \
    -v db_name=ai_bi_db -v ro_user=ai_bi_readonly < example/audit_role.sql
  docker exec -i ai_bi_postgres psql -U test_user -d ai_bi_db \
    -v agent_user=ai_bi_agent -v agent_password=agent_pwd \
    -v db_name=ai_bi_db -v owner_role=test_user \
    -v ro_user=ai_bi_readonly < example/agent_role.sql
  ```
- **Postgres installed natively on your host** → run `db_user_setup.py` first
  to create the database and both roles, then `make demo-data` with
  `SEED_DATABASE_URL` pointing at the owner role.

## Prerequisites

- Project dependencies installed (`make install-dev` from the repo root).
- A reachable PostgreSQL instance (Docker or host).
- For `db_user_setup.py`: `sudo` access and a local `postgres` superuser role
  (the default on Debian/Ubuntu/Fedora packages of PostgreSQL).

## 1. Create the database and roles (host Postgres only)

```bash
DB_OWNER_PASSWORD='<owner pw>' DB_READONLY_PASSWORD='<api pw>' \
  python example/db_user_setup.py
```

| Env var | Default |
|---------|---------|
| `DB_NAME` | `ai_bi_db` |
| `DB_OWNER_USER` / `DB_OWNER_PASSWORD` | `ai_bi_owner` / `owner_pwd` |
| `DB_READONLY_USER` / `DB_READONLY_PASSWORD` | `ai_bi_readonly` / `readonly_pwd` |

The defaults are for local development only. The script is idempotent:
re-running it re-applies privileges and rotates both passwords. Values are
passed to `psql` as variables, never formatted into SQL.

## 2. Load sample data

```bash
make demo-data
```

It loads the demo shop that the README's example uses (`customers`,
`products`, `orders` and `order_items`, from
[evals/dataset.py](../evals/dataset.py)) into `QUERYABLE_SCHEMA` (default
`public`), replacing those four tables. It connects with
`SEED_DATABASE_URL` (an **owner** role, since seeding writes). The default is:

```
postgresql+psycopg2://test_user:test_pwd@localhost:5433/ai_bi_db
```

Port `5433` matches the host-side mapping for the dockerized Postgres in
[docker-compose.yml](../docker-compose.yml). Set `SEED_DATABASE_URL` if:

- you ran `db_user_setup.py` against a host Postgres → use `ai_bi_owner:<pw>@localhost:5432/ai_bi_db`,
- you changed credentials or `POSTGRES_HOST_PORT`,
- or you are pointing at a remote database.

## Verifying the seed

```bash
# Dockerized Postgres
docker exec -it ai_bi_postgres psql -U test_user -d ai_bi_db -c \
  "SELECT category, COUNT(*) FROM products GROUP BY category ORDER BY 2 DESC;"
```

You can then issue a natural-language query against the running API, e.g.

```json
POST /api/v1/query
{ "question": "What are the top 3 products by revenue?" }
```
