#!/usr/bin/env bash
# Daily entry point for cron/launchd. Safe to run without activating the venv.
# Output is appended to logs/run.log.
set -uo pipefail
cd "$(dirname "$0")/.."
mkdir -p logs
PY=".venv/bin/python"
if [ ! -x "$PY" ]; then
    echo "No .venv found. Run setup first (see HOWTO.md):" | tee -a logs/run.log
    echo '  python3 -m venv .venv && .venv/bin/python -m pip install -e ".[audio]"' | tee -a logs/run.log
    exit 1
fi
echo "===== $(date) =====" >> logs/run.log
PYTHONIOENCODING=utf-8 "$PY" -m rss_triage.cli run >> logs/run.log 2>&1
