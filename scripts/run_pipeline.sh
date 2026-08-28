#!/usr/bin/env bash
# Cron/launchd-friendly entry point — safe to call without activating the
# venv first, same as run_pipeline.bat on Windows.
set -euo pipefail
cd "$(dirname "$0")/.."

PY=".venv/bin/python"
if [ ! -x "$PY" ]; then
    echo "No .venv found. Run setup first:"
    echo "  python3 -m venv .venv"
    echo "  .venv/bin/python -m pip install -e ."
    exit 1
fi

"$PY" -m rss_triage.cli run
