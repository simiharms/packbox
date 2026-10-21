#!/bin/bash
# stops the order portal running on http://127.0.0.1:8770 (and the knapsack it started) - for when its window is
# hidden or lost. A new start (start_portal.command) also stops an older portal by itself.
cd "$(dirname "$0")"
PYV="$HOME/.knapsack/venv/bin/python"
[ -x "$PYV" ] || PYV="python3"
"$PYV" run_portal.py --stop "$@"
