# Sourced by ci-postgres.sh and load-test.sh: a throwaway postgres:18 with
# the three shipped role scripts applied, as ci.yaml runs them.
#
#   start_postgres <container name>    sets TEST_POSTGRES_{OWNER,READONLY,
#                                      AUDIT,AGENT}_URL
#
# The caller removes the container (docker rm -f) when it is done.

start_postgres() {
  local name=$1 root port base ready=0
  root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

  # A random free host port, so it never clashes with compose or anything else.
  docker run -d --rm --name "$name" \
    -e POSTGRES_USER=test_user -e POSTGRES_PASSWORD=test_pwd -e POSTGRES_DB=ai_bi_db \
    -p 127.0.0.1::5432 -v "$root/example:/example:ro" postgres:18 >/dev/null

  for _ in $(seq 1 60); do
    # pg_isready can pass during the image's init restart; a query can't.
    if docker exec "$name" psql -U test_user -d ai_bi_db -qAtc 'select 1' >/dev/null 2>&1; then
      ready=1
      break
    fi
    sleep 1
  done
  [ "$ready" = 1 ] || { echo "$0: Postgres did not start." >&2; return 1; }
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
  export TEST_POSTGRES_OWNER_URL="$base://test_user:test_pwd@127.0.0.1:$port/ai_bi_db"
  export TEST_POSTGRES_READONLY_URL="$base://ai_bi_readonly:readonly_pwd@127.0.0.1:$port/ai_bi_db"
  export TEST_POSTGRES_AUDIT_URL="$base://ai_bi_audit_writer:audit_pwd@127.0.0.1:$port/ai_bi_db"
  export TEST_POSTGRES_AGENT_URL="$base://ai_bi_agent:agent_pwd@127.0.0.1:$port/ai_bi_db"
}
