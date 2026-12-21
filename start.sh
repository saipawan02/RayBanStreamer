#!/usr/bin/env bash
# Start the complete local stack from the repository root.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
START_ALL="$SCRIPT_DIR/start-all.sh"

if [[ ! -x "$START_ALL" ]]; then
    chmod +x "$START_ALL"
fi

# start-all.sh owns the service lifecycle, including MediaMTX, telemetry,
# relay, voice agent, Control Room, and the optional FFplay viewer.
"$START_ALL" "$@"

# Do not let the launcher claim success unless the dashboard is reachable.
if ! command -v curl >/dev/null 2>&1; then
    echo "ERROR: curl is required to verify the Control Room." >&2
    exit 1
fi

for attempt in {1..10}; do
    if curl --fail --silent --max-time 3 http://127.0.0.1:8090/ >/dev/null; then
        echo "Control Room ready: http://127.0.0.1:8090"
        exit 0
    fi
    sleep 1
done

echo "ERROR: Control Room did not become ready on port 8090." >&2
echo "See $SCRIPT_DIR/logs/control_room.log for details." >&2
exit 1
