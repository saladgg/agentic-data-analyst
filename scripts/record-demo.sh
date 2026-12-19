#!/usr/bin/env bash
# Records the README's demo GIF (docs/assets/demo.gif): the web app and the
# real API, with recorded model answers, on a throwaway postgres:18. Needs
# Docker, ffmpeg and `make web-install`.
#
#   make demo-gif
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
. "$root/scripts/demo-postgres.sh"
cd "$root/web"
rm -rf demo-results
pnpm build
AIBI_DEMO=1 pnpm exec playwright test --config playwright.demo.config.ts
video=$(find demo-results -name '*.webm' | head -n1)
out="$root/docs/assets/demo.gif"
mkdir -p "$(dirname "$out")"
# 3 frames a second, 600 px wide, 32 colours: under the 500 KB that the
# large-file hook allows, with the chart's highlight still blue.
filters="fps=3,scale=600:-1:flags=lanczos"
ffmpeg -loglevel error -y -i "$video" \
  -vf "$filters,split[a][b];[a]palettegen=max_colors=32:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle" \
  "$out"
echo "record-demo: $out ($(du -h "$out" | cut -f1))"
