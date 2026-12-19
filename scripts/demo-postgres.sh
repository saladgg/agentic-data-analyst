# Sourced: a throwaway postgres:18 for the demo, removed on exit, unless
# EVAL_DATABASE_URL is set already. Exports EVAL_DATABASE_URL.
if [ -z "${EVAL_DATABASE_URL:-}" ]; then
  demo_pg="aibi-demo-$$"
  trap 'docker rm -f "$demo_pg" >/dev/null 2>&1 || true' EXIT
  docker run -d --rm --name "$demo_pg" \
    -e POSTGRES_USER=test_user -e POSTGRES_PASSWORD=test_pwd -e POSTGRES_DB=ai_bi_db \
    -p 127.0.0.1::5432 postgres:18 >/dev/null
  for _ in $(seq 1 60); do
    docker exec "$demo_pg" psql -U test_user -d ai_bi_db -qAtc 'select 1' >/dev/null 2>&1 && break
    sleep 1
  done
  demo_port=$(docker port "$demo_pg" 5432/tcp | head -n1 | sed 's/.*://')
  export EVAL_DATABASE_URL="postgresql+psycopg2://test_user:test_pwd@127.0.0.1:$demo_port/ai_bi_db"
fi
