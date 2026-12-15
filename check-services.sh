#!/bin/bash
# Check status of all streaming services
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LOG_DIR="$SCRIPT_DIR/logs"

GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo "=================================================="
echo "  Service Status Check"
echo "=================================================="
echo ""

# MediaMTX
echo -n "MediaMTX (Docker):       "
if docker ps | grep -q mediamtx; then
    echo -e "${GREEN}✓ Running${NC}"
else
    echo -e "${RED}✗ Not running${NC}"
fi

# Telemetry Server
echo -n "Telemetry Server:        "
if pgrep -f "uvicorn app.main:app.*8000" > /dev/null; then
    PID=$(pgrep -f "uvicorn app.main:app.*8000")
    echo -e "${GREEN}✓ Running (PID: $PID)${NC}"
    # Test health endpoint
    if curl -s http://localhost:8000/health > /dev/null 2>&1; then
        HEALTH=$(curl -s http://localhost:8000/health)
        echo "  Health: $HEALTH"
    fi
else
    echo -e "${RED}✗ Not running${NC}"
fi

# Relay Service
echo -n "Relay Service (Fixed):   "
if pgrep -f "python.*app_task8.py" > /dev/null; then
    PID=$(pgrep -f "python.*app_task8.py")
    echo -e "${GREEN}✓ Running app_task8.py (PID: $PID)${NC}"
    # Test health endpoint
    if curl -s http://localhost:8001/health > /dev/null 2>&1; then
        HEALTH=$(curl -s http://localhost:8001/health)
        echo "  Health: $HEALTH"
    fi
elif pgrep -f "uvicorn app:app.*8001" > /dev/null; then
    PID=$(pgrep -f "uvicorn app:app.*8001")
    echo -e "${YELLOW}⚠ Running old app.py (PID: $PID) - should use app_task8.py${NC}"
else
    echo -e "${RED}✗ Not running${NC}"
fi

# Voice Agent
echo -n "Voice Agent:             "
if [ -f /tmp/voice_agent.pid ] && ps -p "$(cat /tmp/voice_agent.pid)" > /dev/null 2>&1; then
    PID=$(cat /tmp/voice_agent.pid)
    echo -e "${GREEN}✓ Running (PID: $PID)${NC}"
else
    echo -e "${RED}✗ Not running${NC}"
fi

echo -n "Control Room:            "
if curl --fail --silent --max-time 3 http://127.0.0.1:8090/ > /dev/null; then
    echo -e "${GREEN}Running (http://localhost:8090)${NC}"
else
    echo -e "${RED}Not running${NC}"
fi

echo ""
echo "=================================================="
echo "  Network Ports"
echo "=================================================="
echo ""

# Check ports
for port in 8000 8001 8090 8093 8554 8890; do
    echo -n "Port $port: "
    if ss -ln | grep -q ":$port "; then
        echo -e "${GREEN}✓ Listening${NC}"
    else
        echo -e "${RED}✗ Not listening${NC}"
    fi
done

echo ""
echo "=================================================="
echo "  Data Directories"
echo "=================================================="
echo ""

# Check data directories
DATA_DIR="$(dirname "$0")/data/sessions"
REC_DIR="$(dirname "$0")/data/recordings/glasses"

echo "Session data: $DATA_DIR"
if [ -d "$DATA_DIR" ]; then
    SESSION_COUNT=$(find "$DATA_DIR" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | wc -l)
    echo "  $SESSION_COUNT session(s) found"
    if [ $SESSION_COUNT -gt 0 ]; then
        echo "  Latest sessions:"
        ls -t "$DATA_DIR" | head -3 | while read session; do
            echo "    - $session"
        done
    fi
else
    echo -e "  ${YELLOW}Directory does not exist${NC}"
fi

echo ""
echo "Recordings: $REC_DIR"
if [ -d "$REC_DIR" ]; then
    REC_COUNT=$(find "$REC_DIR" -name "*.mp4" 2>/dev/null | wc -l)
    echo "  $REC_COUNT recording(s) found"
    if [ $REC_COUNT -gt 0 ]; then
        echo "  Latest recordings:"
        ls -t "$REC_DIR"/*.mp4 2>/dev/null | head -3 | while read file; do
            SIZE=$(du -h "$file" | cut -f1)
            echo "    - $(basename "$file") ($SIZE)"
        done
    fi
else
    echo -e "  ${YELLOW}Directory does not exist${NC}"
fi

echo ""
echo "=================================================="
echo "  Quick Actions"
echo "=================================================="
echo ""
echo "View stream:        ffplay rtsp://localhost:8554/glasses"
echo "Test pattern:       ./project_tools/synthetic_publisher.sh localhost test-passphrase"
echo "Telemetry logs:     tail -f $LOG_DIR/telemetry.log"
echo "Relay logs:         tail -f $LOG_DIR/task8_relay.log"
echo "Voice Agent logs:   tail -f $LOG_DIR/voice_agent.log"
echo "MediaMTX logs:      docker logs -f mediamtx"
echo ""
