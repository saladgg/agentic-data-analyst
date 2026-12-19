#!/usr/bin/env bash
# CI's wheel smoke test: build the wheel and import the app from a clean
# venv, so a module or data file missing from the package fails here, not
# after release.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$root"
uv build --wheel -q -o "$work/dist"
uv venv -q "$work/venv"
VIRTUAL_ENV="$work/venv" uv pip install -q "$work"/dist/*.whl
cd "$work"
API_KEY=wheel-smoke-key DATABASE_URL=sqlite:// "$work/venv/bin/python" -I -c \
  "import agentic_data_analyst.main, agentic_data_analyst.agent.worker; from importlib.resources import files; assert files('agentic_data_analyst.agent.migrations').joinpath('script.py.mako').is_file(); assert files('agentic_data_analyst.agent.report.render').joinpath('templates/report.html.j2').is_file()"
echo "wheel-smoke: ok"
