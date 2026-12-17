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

. "$root/scripts/postgres-container.sh"
start_postgres "$name"
export SKIP_DOTENV=1 API_KEY=test-api-key DATABASE_URL=sqlite:///./test.db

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
