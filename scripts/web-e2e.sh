#!/usr/bin/env bash
# The web app's browser tests: the production build of web/ against the real
# API with recorded model answers (web/e2e/api_server.py), on a throwaway
# postgres:18, or on EVAL_DATABASE_URL when it is set (CI's service).
#
#   make web-e2e          (after `make web-install`; extra arguments in ARGS)
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)

if [ -z "${EVAL_DATABASE_URL:-}" ]; then
  name="aibi-web-e2e-$$"
  trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
  docker run -d --rm --name "$name" \
    -e POSTGRES_USER=test_user -e POSTGRES_PASSWORD=test_pwd -e POSTGRES_DB=ai_bi_db \
    -p 127.0.0.1::5432 postgres:18 >/dev/null
  for _ in $(seq 1 60); do
    docker exec "$name" psql -U test_user -d ai_bi_db -qAtc 'select 1' >/dev/null 2>&1 && break
    sleep 1
  done
  port=$(docker port "$name" 5432/tcp | head -n1 | sed 's/.*://')
  export EVAL_DATABASE_URL="postgresql+psycopg2://test_user:test_pwd@127.0.0.1:$port/ai_bi_db"
fi

cd "$root/web"
pnpm build
pnpm e2e "$@"
