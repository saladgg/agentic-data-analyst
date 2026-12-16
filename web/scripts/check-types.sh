#!/bin/sh
# Fails when src/lib/schema.d.ts wasn't generated from openapi.json.
set -eu
made=$(mktemp -d)
trap 'rm -rf "$made"' EXIT
pnpm exec openapi-typescript openapi.json -o "$made/schema.d.ts" >/dev/null
pnpm exec prettier --stdin-filepath src/lib/schema.d.ts <"$made/schema.d.ts" >"$made/formatted.d.ts"
cmp -s "$made/formatted.d.ts" src/lib/schema.d.ts || {
  echo "src/lib/schema.d.ts is out of date: run 'make web-types'." >&2
  exit 1
}
