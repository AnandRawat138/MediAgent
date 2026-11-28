#!/usr/bin/env bash
# All system experiments, in order. Each result file is kept, so a rerun resumes.
cd "$(dirname "$0")"
PY=../.venv/Scripts/python
run() { echo "=== $1 $(date +%H:%M:%S)"; "$PY" "$@" 2>&1 | grep -v -E "fitz|warnings.warn"; }
run e07_concurrency.py --reps 5
run e08_recovery.py
run e11_events.py
run e09_load.py
run e10_security.py
echo "=== system experiments finished $(date +%H:%M:%S)"
