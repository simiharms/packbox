#!/bin/bash
# knapsack 7 launcher for macOS (also works on Linux). Runs next to knapsack 6: its own Python environment and port.
#   Double-click in Finder, or run in Terminal:   sh ~/Desktop/knapsack7/start_knapsack_app.command
#   The browser opens http://127.0.0.1:8800 (8801-8819 when that port is busy).
# First start: creates a private Python environment in ~/.knapsack7/venv and installs the packages
# (a few minutes, ~350 MB download). Later starts take a few seconds. Ctrl+C or closing the window stops knapsack.

cd "$(dirname "$0")" || exit 1
chmod +x "$0" 2>/dev/null
VENV="$HOME/.knapsack7/venv"          # knapsack 6 has its own environment: a failed setup here never removes it
PYV="$VENV/bin/python"
echo "knapsack 7: launcher in $(pwd)"

fail() { echo; echo "knapsack: $1"; echo "Press Enter to close."; read -r _; exit 1; }

# Python 3.10-3.14 (3.14 only on Apple silicon: nlopt, which the CAD kernel needs, has no Intel build for it yet;
# 3.15: the CAD kernel and the collision library have no builds for it yet)
ok_py() {
  "$1" -c 'import sys, platform
v = sys.version_info[:2]
ok = (3, 10) <= v <= (3, 14) and not (v == (3, 14) and platform.machine() == "x86_64")
sys.exit(0 if ok else 1)' >/dev/null 2>&1
}

deps_ok() { "$PYV" -c "import cadquery, trimesh, fcl, scipy, numpy, matplotlib, lxml, networkx" >/dev/null 2>&1; }

setup() {
  echo "knapsack: looking for Python 3.10 - 3.14 ..."
  PY=""
  for c in python3.13 python3.12 python3.11 python3.14 python3 \
           /opt/homebrew/bin/python3 /usr/local/bin/python3 \
           /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
           /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 \
           /Library/Frameworks/Python.framework/Versions/3.12/bin/python3; do
    p=$(command -v "$c" 2>/dev/null) || continue
    # macOS: /usr/bin/python3 is only a stub until the Command Line Tools are installed (running it opens an
    # install dialog), so it counts only when they are there
    if [ "$p" = /usr/bin/python3 ] && [ "$(uname)" = Darwin ] && ! xcode-select -p >/dev/null 2>&1; then continue; fi
    if ok_py "$p"; then PY="$p"; break; fi
  done
  [ -n "$PY" ] || fail "no suitable Python found (need 3.10 - 3.14; 3.10 - 3.13 on an Intel Mac; 3.15 does not work yet).
Install Python 3.14 from https://www.python.org/downloads/macos/ (on an Intel Mac: brew install python@3.13)
and start this again."
  echo "knapsack: first start - setting up with $("$PY" --version) in $VENV"
  echo "         (about 350 MB download, 2 GB on disk, a few minutes - only needed once)"
  rm -rf "$VENV"; mkdir -p "$(dirname "$VENV")"
  "$PY" -m venv "$VENV" || fail "could not create the Python environment"
  "$PYV" -m pip install --upgrade pip || fail "pip upgrade failed (internet connection?)"
  "$PYV" -m pip install -r requirements.txt || { rm -rf "$VENV"; fail "package installation failed - see the messages above"; }
}

if [ -x "$PYV" ]; then
  echo "knapsack: checking the Python environment in $VENV"
  echo "          (after a restart of the Mac this can take up to a minute) ..."
fi
if [ ! -x "$PYV" ] || ! deps_ok; then
  setup
  deps_ok || fail "packages installed but cannot be imported - see the messages above"
fi
echo "knapsack: starting (first launch of the CAD kernel can take ~10 s) ..."
"$PYV" knapsack_app.py "$@"
rc=$?
if [ $rc -ne 0 ] && [ $rc -ne 130 ]; then
  echo; echo "knapsack stopped with an error (see above). Press Enter to close."; read -r _
fi
