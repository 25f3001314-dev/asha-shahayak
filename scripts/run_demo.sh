#!/usr/bin/env bash
# One command to start the demo. Safe to run again: settings are kept in demo_run/.env.demo.
#   bash scripts/run_demo.sh
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; else PY="${PYTHON:-python3}"; fi
exec "$PY" -m asha_shahayak.cli demo-up "$@"
