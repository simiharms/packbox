#!/bin/sh
# Linux / macOS: same as start_knapsack_app.command (knapsack 7: sets up ~/.knapsack7/venv on first start,
# port 8800).
exec bash "$(dirname "$0")/start_knapsack_app.command" "$@"
