#!/usr/bin/env bash
# The demo without an OpenAI key: the web app and the real API on a
# throwaway postgres:18, with the model's answers replayed from the
# recordings (web/e2e/api_server.py). Everything else is as shipped: the
# guard, the runner, the validation, the reports. Only recorded objectives
# and questions get an answer. Needs Docker and `make web-install`.
#
#   make demo        then http://localhost:3000 (DEMO_PORT); Ctrl-C stops it
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
port="${DEMO_PORT:-3000}"
. "$root/scripts/demo-postgres.sh"
cd "$root"
(cd web && pnpm build >/dev/null)
AIBI_DEMO=1 uv run python web/e2e/api_server.py >"${TMPDIR:-/tmp}/aibi-demo-api.log" 2>&1 &
api=$!
trap 'kill "$api" 2>/dev/null || true; [ -n "${demo_pg:-}" ] && docker rm -f "$demo_pg" >/dev/null 2>&1 || true' EXIT
for _ in $(seq 1 60); do
  curl -fs http://127.0.0.1:8787/api/health/live >/dev/null 2>&1 && break
  kill -0 "$api" 2>/dev/null || { cat "${TMPDIR:-/tmp}/aibi-demo-api.log"; exit 1; }
  sleep 1
done
cat <<MSG

  Demo: http://localhost:$port (recorded model answers; Ctrl-C stops it)

  Investigate, counting back from 2025-12-31:
    Compare monthly revenue by country for the six months to the end of
    December 2025 and identify the largest decline.
  Tick "Let me approve the plan before it runs" to see an approval.
  Ask: the example questions on the Ask page.

MSG
cd web
ENV=development API_BASE_URL=http://127.0.0.1:8787 API_KEY=web-e2e-key \
  sh e2e/serve.sh "$port"
