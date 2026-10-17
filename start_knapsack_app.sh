#!/bin/sh
# Linux / macOS: same as start_knapsack_app.command (sets up the Python environment on first start).
exec bash "$(dirname "$0")/start_knapsack_app.command" "$@"
