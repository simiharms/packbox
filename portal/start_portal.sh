#!/bin/sh
# Linux / macOS: same as start_portal.command
exec bash "$(dirname "$0")/start_portal.command" "$@"
