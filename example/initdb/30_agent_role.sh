#!/usr/bin/env bash
# Runs once, on first start of the compose Postgres container (empty
# volume), after 20_audit_role.sh. Creates the agent schema and the role
# the API and the worker keep analysis runs as. The tables come from the
# `migrate` compose service (python -m agentic_data_analyst.agent.migrate).
set -euo pipefail

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v agent_user="${APP_DB_AGENT_USER:-ai_bi_agent}" \
  -v agent_password="${APP_DB_AGENT_PASSWORD:-agent_pwd}" \
  -v db_name="$POSTGRES_DB" \
  -v owner_role="$POSTGRES_USER" \
  -v ro_user="${APP_DB_READONLY_USER:-ai_bi_readonly}" \
  -f /docker-entrypoint-initdb.d/agent_role.sql.in
