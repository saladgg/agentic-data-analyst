#!/usr/bin/env bash
# The load test of analysis runs (agent backlog RELY-6): scripts/load_test.py
# on a throwaway postgres:18 and redis:8, removed on exit.
#
#   make load-test
#   scripts/load-test.sh --concurrency 8 --pool-size 2 --max-overflow 0
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
pg="aibi-load-pg-$$" redis="aibi-load-redis-$$"
trap 'docker rm -f "$pg" "$redis" >/dev/null 2>&1 || true' EXIT

. "$root/scripts/postgres-container.sh"
start_postgres "$pg"
docker run -d --rm --name "$redis" -p 127.0.0.1::6379 redis:8 >/dev/null
port=$(docker port "$redis" 6379/tcp | head -n1 | sed 's/.*://')

cd "$root"
SKIP_DOTENV=1 LOAD_REDIS_URL="redis://127.0.0.1:$port/0" \
  uv run python -m scripts.load_test "$@"
