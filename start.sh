#!/usr/bin/env bash
# Start the complete local stack from the repository root.
set -e
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$SCRIPT_DIR/start-all.sh" "$@"
