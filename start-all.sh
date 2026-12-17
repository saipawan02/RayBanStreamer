#!/bin/bash
# Start all streaming services for Ray-Ban Meta glasses
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LOG_DIR="$SCRIPT_DIR/logs"
mkdir -p "$LOG_DIR"
cd "$SCRIPT_DIR"

echo "=================================================="
echo "  Ray-Ban Meta Glasses Streaming - Start All"
echo "=================================================="
echo ""

# Color codes
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m' # No Color

# Check prerequisites
echo "Checking prerequisites..."

if ! command -v docker &> /dev/null; then
    echo -e "${RED}✗ Docker not found${NC}"
    echo "  Install: sudo apt install docker.io docker-compose"
    exit 1
fi

if ! command -v python3 &> /dev/null; then
    echo -e "${RED}✗ Python3 not found${NC}"
    exit 1
fi

if ! command -v curl &> /dev/null; then
    echo -e "${RED}curl not found (needed for service readiness checks)${NC}"
    exit 1
fi

if ! command -v ffmpeg &> /dev/null; then
    echo -e "${RED}FFmpeg not found (needed for video relay)${NC}"
    echo "  Install: sudo apt install ffmpeg"
    exit 1
fi

echo -e "${GREEN}✓ Prerequisites OK${NC}"
echo ""

# 1. Start MediaMTX
echo "=================================================="
echo "Starting MediaMTX (streaming server)..."
echo "=================================================="
cd "$SCRIPT_DIR/server/mediamtx"

if [ ! -f ".env" ]; then
    echo -e "${YELLOW}⚠ Creating .env from .env.example${NC}"
    cp .env.example .env
fi

docker compose up -d
if [ $? -eq 0 ]; then
    echo -e "${GREEN}✓ MediaMTX started${NC}"
    echo "  RTSP: rtsp://localhost:8554/glasses"
    echo "  SRT:  srt://localhost:8890"
else
    echo -e "${RED}✗ Failed to start MediaMTX${NC}"
    exit 1
fi
echo ""

# Wait for MediaMTX to initialize
sleep 2

# 2. Start Telemetry Server
echo "=================================================="
echo "Starting Telemetry Server (IMU data)..."
echo "=================================================="
cd "$SCRIPT_DIR/server/telemetry"

if [ ! -d "venv" ]; then
    echo "Creating Python virtual environment..."
    python3 -m venv venv
    source venv/bin/activate
    pip install -q -e '.[dev]'
else
    source venv/bin/activate
fi

if [ ! -f ".env" ]; then
    echo -e "${YELLOW}⚠ Creating .env${NC}"
    cat > .env <<EOF
DATA_ROOT=/tmp/glasses
TELEMETRY_TOKEN=test-token-change-me-in-production
TELEMETRY_BIND=0.0.0.0
PART_SECONDS=5
PART_ROWS=1000
LOG_LEVEL=info
EOF
fi

# Load environment variables
set -a
source .env
set +a

# Check if already running
if pgrep -f "uvicorn app.main:app.*8000" > /dev/null; then
    echo -e "${YELLOW}⚠ Telemetry server already running${NC}"
else
    # Start in background with proper log redirection
    nohup uvicorn app.main:app \
        --host 0.0.0.0 \
        --port 8000 \
        --ws-max-size 1048576 \
        --log-level info \
        > "$LOG_DIR/telemetry.log" 2>&1 &

    TELEMETRY_PID=$!
    echo $TELEMETRY_PID > /tmp/telemetry.pid

    sleep 2

    # Verify it started
    if ps -p $TELEMETRY_PID > /dev/null; then
        echo -e "${GREEN}✓ Telemetry server started (PID: $TELEMETRY_PID)${NC}"
        echo "  WebSocket: ws://localhost:8000/ingest/<session_id>"
        echo "  Logs: $LOG_DIR/telemetry.log"
    else
        echo -e "${RED}✗ Failed to start telemetry server${NC}"
        cat "$LOG_DIR/telemetry.log"
        exit 1
    fi
fi
echo ""

# 3. Start Relay Service (with all bug fixes)
echo "=================================================="
echo "Starting Relay Service (video/audio)..."
echo "=================================================="
cd "$SCRIPT_DIR/server/relay"

if [ ! -d "venv" ]; then
    echo "Creating Python virtual environment..."
    python3 -m venv venv
    source venv/bin/activate
    pip install -q -r requirements.txt
else
    source venv/bin/activate
fi

# Check if already running
if pgrep -f "python.*app_task8.py" > /dev/null; then
    echo -e "${YELLOW}⚠ Relay service already running${NC}"
else
    nohup python3 app_task8.py \
        > "$LOG_DIR/task8_relay.log" 2>&1 &

    RELAY_PID=$!
    echo $RELAY_PID > /tmp/task8_relay.pid

    sleep 2

    # Verify it started
    if ps -p $RELAY_PID > /dev/null; then
        echo -e "${GREEN}✓ Relay service started (PID: $RELAY_PID)${NC}"
        echo "  WebSocket: ws://localhost:8001/media/<session_id>"
        echo "  Logs: $LOG_DIR/task8_relay.log"
        echo "  Version: app_task8.py (with FFmpeg dual-input fixes)"
    else
        echo -e "${RED}✗ Failed to start relay service${NC}"
        cat "$LOG_DIR/task8_relay.log"
        exit 1
    fi
fi
echo ""

# 4. Start Voice Agent
echo "=================================================="
echo "Starting Voice Agent (transcription and skills)..."
echo "=================================================="
cd "$SCRIPT_DIR/voice_agent"

if [ ! -d ".venv" ]; then
    echo "Creating voice-agent virtual environment..."
    python3 -m venv .venv
fi
if ! .venv/bin/python -c 'import cv2, sherpa_onnx, sentencepiece, faster_whisper, paramiko, jsonschema, langgraph.graph, mcp.server.fastmcp' >/dev/null 2>&1; then
    .venv/bin/python -m pip install -q -r requirements.txt
fi

LLM_PROVIDER_VALUE="${LLM_PROVIDER:-$(sed -n 's/^LLM_PROVIDER=//p' .env 2>/dev/null | tail -n 1)}"
if [ "${LLM_PROVIDER_VALUE,,}" = "qwen" ] || [ "${LLM_PROVIDER_VALUE,,}" = "minicpm" ]; then
    VOICE_AGENT_CONFIGURED=1
elif [ "${LLM_PROVIDER_VALUE,,}" = "claude" ]; then
    if [ -n "${ANTHROPIC_API_KEY:-${CLAUDE_API_KEY:-}}" ] ||
       { [ -f ".env" ] && grep -Eq '^(ANTHROPIC_API_KEY|CLAUDE_API_KEY)=.' .env; }; then
        VOICE_AGENT_CONFIGURED=1
    else
        VOICE_AGENT_CONFIGURED=0
    fi
elif [ -f ".env" ] && grep -q '^GEMINI_API_KEY=.' .env; then
    VOICE_AGENT_CONFIGURED=1
elif [ -n "${GEMINI_API_KEY:-}" ]; then
    VOICE_AGENT_CONFIGURED=1
else
    VOICE_AGENT_CONFIGURED=0
fi

if [ "$VOICE_AGENT_CONFIGURED" -eq 1 ]; then
    if [ -f /tmp/voice_agent.pid ] && ps -p "$(cat /tmp/voice_agent.pid)" > /dev/null 2>&1; then
        echo -e "${YELLOW}⚠ Voice Agent already running${NC}"
    else
        nohup .venv/bin/python main.py > "$LOG_DIR/voice_agent.log" 2>&1 &
        VOICE_AGENT_PID=$!
        echo $VOICE_AGENT_PID > /tmp/voice_agent.pid
        sleep 2
        if ps -p "$VOICE_AGENT_PID" > /dev/null 2>&1; then
            echo -e "${GREEN}✓ Voice Agent started (PID: $VOICE_AGENT_PID)${NC}"
            echo "  Logs: $LOG_DIR/voice_agent.log"
        else
            echo -e "${RED}✗ Voice Agent failed to start${NC}"
            tail -n 40 "$LOG_DIR/voice_agent.log"
            exit 1
        fi
    fi
    AGENT_READY=0
    for attempt in 1 2 3 4 5 6 7 8 9 10; do
        if curl --fail --silent --max-time 2 http://127.0.0.1:8093/health > /dev/null; then
            AGENT_READY=1
            break
        fi
        sleep 1
    done
    if [ "$AGENT_READY" -ne 1 ]; then
        echo -e "${RED}Voice Agent did not open its command endpoint on port 8093${NC}"
        tail -n 40 "$LOG_DIR/voice_agent.log"
        exit 1
    fi
else
    echo -e "${RED}Voice Agent not started: configure the selected provider in voice_agent/.env${NC}"
    exit 1
fi
echo ""

# 5. Start Control Room
echo "=================================================="
echo "Starting Control Room (dashboard and agent commands)..."
echo "=================================================="
cd "$SCRIPT_DIR"
if curl --fail --silent --max-time 3 http://127.0.0.1:8090/ > /dev/null; then
    echo -e "${YELLOW}Control Room already running on port 8090${NC}"
else
    TELEMETRY_URL=http://127.0.0.1:8000 \
    RELAY_URL=http://127.0.0.1:8001 \
    MEDIA_API_URL=http://127.0.0.1:9997 \
    VOICE_AGENT_URL=http://127.0.0.1:8093 \
        nohup python3 project_tools/dashboard_server.py --host 0.0.0.0 --port 8090 \
        > "$LOG_DIR/control_room.log" 2>&1 &
    CONTROL_ROOM_PID=$!
    echo "$CONTROL_ROOM_PID" > /tmp/control_room.pid
    sleep 1
    if ! curl --fail --silent --max-time 3 http://127.0.0.1:8090/ > /dev/null; then
        echo -e "${RED}Control Room failed to start${NC}"
        tail -n 40 "$LOG_DIR/control_room.log"
        exit 1
    fi
    echo -e "${GREEN}Control Room started (PID: $CONTROL_ROOM_PID)${NC}"
    echo "  Logs: $LOG_DIR/control_room.log"
fi
echo ""

# 6. Start FFplay to view the stream
echo "=================================================="
echo "Starting FFplay (stream viewer)..."
echo "=================================================="

if ! command -v ffplay &> /dev/null; then
    echo -e "${YELLOW}⚠ FFplay not found - install with: sudo apt install ffmpeg${NC}"
else
    # Check if ffplay is already running with this stream
    if pgrep -f "ffplay.*rtsp://localhost:8554/glasses" > /dev/null; then
        echo -e "${YELLOW}⚠ FFplay already viewing stream${NC}"
    else
        # Start ffplay in background to view the RTSP stream
        ffplay -window_title "Ray-Ban Glasses Stream" rtsp://localhost:8554/glasses > /dev/null 2>&1 &
        FFPLAY_PID=$!
        echo $FFPLAY_PID > /tmp/ffplay.pid
        sleep 1

        if ps -p $FFPLAY_PID > /dev/null; then
            echo -e "${GREEN}✓ FFplay started (PID: $FFPLAY_PID)${NC}"
            echo "  Viewing: rtsp://localhost:8554/glasses"
            echo "  Window: Ray-Ban Glasses Stream"
        else
            echo -e "${YELLOW}⚠ FFplay may not have started (this is OK if no stream yet)${NC}"
        fi
    fi
fi
echo ""

# Prefer Wi-Fi when the phone and glasses are on the same wireless network.
LOCAL_IP=$(ip -4 -o addr show scope global | awk '$2 ~ /^wl/ {sub(/\/.*/, "", $4); print $4; exit}')
if [ -z "$LOCAL_IP" ]; then
    LOCAL_IP=$(hostname -I | awk '{print $1}')
fi

# Summary
echo "=================================================="
echo "  All Services Started Successfully!"
echo "=================================================="
echo ""
echo "Services:"
echo -e "  ${GREEN}✓${NC} MediaMTX       - Port 8554 (RTSP), 8890 (SRT)"
echo -e "  ${GREEN}✓${NC} Telemetry      - Port 8000 (WebSocket)"
echo -e "  ${GREEN}✓${NC} Relay (Fixed)  - Port 8001 (WebSocket, app_task8.py)"
echo -e "  ${GREEN}✓${NC} Voice Agent    - Port 8093 (Control Room commands)"
echo -e "  ${GREEN}✓${NC} Control Room   - Port 8090 (http://${LOCAL_IP}:8090)"
echo -e "  ${GREEN}✓${NC} FFplay Viewer  - Viewing RTSP stream"
echo ""
echo "=================================================="
echo "  📱 ANDROID APP CONFIGURATION"
echo "=================================================="
echo ""
echo -e "${YELLOW}Configure these settings in your phone app:${NC}"
echo ""
echo "  Server Host:      ${GREEN}${LOCAL_IP}${NC}"
echo "  WebSocket Token:  ${GREEN}Use TELEMETRY_TOKEN from server/telemetry/.env${NC}"
echo ""
echo "The app will connect to:"
echo "  • Telemetry (IMU): ws://${LOCAL_IP}:8000"
echo "  • Media (Video):   ws://${LOCAL_IP}:8001"
echo "  • Control (Speech): ws://${LOCAL_IP}:8001/control/<session_id>"
echo ""
echo "=================================================="
echo ""
echo "Data directories:"
echo "  Sessions:    $SCRIPT_DIR/data/sessions/"
echo "  Recordings:  $SCRIPT_DIR/data/recordings/glasses/"
echo ""
echo "View stream on this machine:"
echo "  ffplay rtsp://localhost:8554/glasses"
echo "  mpv rtsp://localhost:8554/glasses"
echo ""
echo "Check status:"
echo "  ./check-services.sh"
echo ""
echo "Stop all services:"
echo "  ./stop-all.sh"
echo ""
echo "Next steps:"
echo "  1. Install Android app: cd android && ./gradlew installDebug"
echo "  2. Configure app with IP shown above: ${GREEN}${LOCAL_IP}${NC}"
echo "  3. Start streaming from glasses"
echo ""
