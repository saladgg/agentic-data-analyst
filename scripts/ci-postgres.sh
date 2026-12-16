#!/usr/bin/env bash
# The Postgres half of CI's test job, locally: a throwaway postgres:18, the
# three shipped role scripts (as ci.yaml runs them), the integration suite
# (which must not skip) and both evaluation harnesses (golden questions,
# agent cases) on recorded answers.
#
#   make test-postgres          (also the pre-push hook `postgres`)
#
# Needs Docker. Without it, it says so and exits 0 unless
# REQUIRE_POSTGRES=1, so a push from a machine without Docker isn't blocked
# (CI still runs these). The container is removed on exit, whatever happens.
set -euo pipefail

if ! docker info >/dev/null 2>&1; then
  if [ "${REQUIRE_POSTGRES:-0}" = 1 ]; then
    echo "ci-postgres: Docker is not available." >&2
    exit 1
  fi
  echo "ci-postgres: Docker is not available; skipping (CI runs these)."
  exit 0
fi

root=$(cd "$(dirname "$0")/.." && pwd)
name="aibi-ci-pg-$$"
cleanup() { docker rm -f "$name" >/dev/null 2>&1 || true; }
trap cleanup EXIT

# A random free host port, so it never clashes with compose or anything else.
docker run -d --rm --name "$name" \
  -e POSTGRES_USER=test_user -e POSTGRES_PASSWORD=test_pwd -e POSTGRES_DB=ai_bi_db \
  -p 127.0.0.1::5432 -v "$root/example:/example:ro" postgres:18 >/dev/null

ready=0
for _ in $(seq 1 60); do
  # pg_isready can pass during the image's init restart; a query can't.
  if docker exec "$name" psql -U test_user -d ai_bi_db -qAtc 'select 1' >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
[ "$ready" = 1 ] || { echo "ci-postgres: Postgres did not start." >&2; exit 1; }
port=$(docker port "$name" 5432/tcp | head -n1 | sed 's/.*://')

psql_in() { docker exec "$name" psql -q -v ON_ERROR_STOP=1 -U test_user -d ai_bi_db "$@"; }
psql_in -v ro_user=ai_bi_readonly -v ro_password=readonly_pwd \
  -v db_name=ai_bi_db -v owner_role=test_user -f /example/readonly_role.sql
psql_in -v audit_user=ai_bi_audit_writer -v audit_password=audit_pwd \
  -v db_name=ai_bi_db -v ro_user=ai_bi_readonly -f /example/audit_role.sql
psql_in -v agent_user=ai_bi_agent -v agent_password=agent_pwd \
  -v db_name=ai_bi_db -v owner_role=test_user -v ro_user=ai_bi_readonly \
  -f /example/agent_role.sql

base="postgresql+psycopg2"
export SKIP_DOTENV=1 API_KEY=test-api-key DATABASE_URL=sqlite:///./test.db
export TEST_POSTGRES_OWNER_URL="$base://test_user:test_pwd@127.0.0.1:$port/ai_bi_db"
export TEST_POSTGRES_READONLY_URL="$base://ai_bi_readonly:readonly_pwd@127.0.0.1:$port/ai_bi_db"
export TEST_POSTGRES_AUDIT_URL="$base://ai_bi_audit_writer:audit_pwd@127.0.0.1:$port/ai_bi_db"
export TEST_POSTGRES_AGENT_URL="$base://ai_bi_agent:agent_pwd@127.0.0.1:$port/ai_bi_db"

cd "$root"
out=$(mktemp)
trap 'rm -f "$out"; cleanup' EXIT
uv run pytest tests/integration --no-cov -q -p no:sugar | tee "$out"
if grep -q "skipped" "$out"; then
  echo "ci-postgres: integration tests were skipped (CI fails on that)." >&2
  exit 1
fi

EVAL_DATABASE_URL="$TEST_POSTGRES_OWNER_URL" make eval-replay
EVAL_DATABASE_URL="$TEST_POSTGRES_OWNER_URL" make eval-agent-replay
