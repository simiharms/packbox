#!/bin/bash
# order portal launcher (macOS / Linux): sets up the Python environment on the first start (shared with knapsack,
# ~/.knapsack/venv), installs knapsack's and the portal's packages, and starts http://127.0.0.1:8770 with demo data
# on the first start. Ctrl+C or closing the window stops it.
set -e
cd "$(dirname "$0")"
VENV="$HOME/.knapsack/venv"
PYV="$VENV/bin/python"
if ! "$PYV" -c "import cadquery, trimesh, fcl, fastapi, sqlalchemy, argon2, jinja2, multipart" >/dev/null 2>&1; then
  PY=""
  for v in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$v" >/dev/null 2>&1 && "$v" -c "import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,14) else 1)"; then PY="$v"; break; fi
  done
  [ -z "$PY" ] && { echo "Python 3.10 - 3.13 is needed: https://www.python.org/downloads/"; exit 1; }
  echo "order portal: first start - setting up $VENV (a few minutes, only once)"
  [ -x "$PYV" ] || "$PY" -m venv "$VENV"
  "$PYV" -m pip install --upgrade pip
  "$PYV" -m pip install -r ../requirements.txt -r requirements.txt
fi
exec "$PYV" run_portal.py "$@"
