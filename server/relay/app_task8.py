#!/usr/bin/env python3
"""Glasses media relay with timestamped camera and audio-only publishing."""

import asyncio
import hashlib
import json
import logging
import os
import secrets
import struct
import subprocess
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from uuid import UUID, uuid4

from timestamped_publisher import TimestampedPublisher

_script_parents = Path(__file__).resolve().parents
_default_log_dir = (
    _script_parents[2] / "logs" if len(_script_parents) > 2 else Path("/tmp/glasses-relay-logs")
)
LOG_DIR = Path(os.environ.get("RELAY_LOG_DIR", str(_default_log_dir)))
LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s.%(msecs)03d [%(levelname)s] %(name)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
log = logging.getLogger(__name__)

app = FastAPI(title="Glasses Media Relay")

# Configuration
MEDIAMTX_RTMP_URL = os.environ.get("MEDIAMTX_RTMP_URL", "rtmp://127.0.0.1:1935/glasses")

# Active FFmpeg processes and state
ffmpeg_processes: dict[str, subprocess.Popen] = {}
session_state: dict[str, dict] = {}


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=300)
    final: bool = True  # False for progress updates


class ControlConnection:
    def __init__(self, websocket: WebSocket):
        self.websocket = websocket
        self.send_lock = asyncio.Lock()
        self.pending: dict[str, asyncio.Future[str]] = {}


control_connections: dict[str, ControlConnection] = {}


def valid_token(given: str | None) -> bool:
    expected = os.environ.get("TELEMETRY_TOKEN", "")
    return bool(expected) and given is not None and secrets.compare_digest(given, expected)


def valid_session_id(session_id: str) -> bool:
    try:
        return str(UUID(session_id)) == session_id
    except ValueError:
        return False


@app.get("/control/sessions")
async def control_sessions():
    return {"sessions": list(control_connections)}


@app.get("/control/media-sessions")
async def control_media_sessions():
    return {"sessions": [session_id for session_id, process in ffmpeg_processes.items()
                         if process.poll() is None]}


@app.post("/control/{session_id}/speak")
async def speak_to_session(session_id: str, request: SpeakRequest):
    if not valid_session_id(session_id):
        raise HTTPException(status_code=400, detail="Invalid session ID")
    connection = control_connections.get(session_id)
    if connection is None:
        raise HTTPException(status_code=409, detail="App is not connected")
    if len(connection.pending) >= 5:
        raise HTTPException(status_code=429, detail="Too many pending messages")
    message_id = str(uuid4())
    result = asyncio.get_running_loop().create_future()
    connection.pending[message_id] = result
    try:
        async with connection.send_lock:
            await connection.websocket.send_json({
                "type": "speak", "id": message_id, "text": request.text, "final": request.final,
            })
        playback_status = await asyncio.wait_for(result, timeout=45)
        if playback_status != "played":
            raise HTTPException(status_code=502, detail="App could not play the message")
        return {"id": message_id, "status": playback_status}
    except asyncio.TimeoutError as error:
        raise HTTPException(status_code=504, detail="Playback acknowledgement timed out") from error
    except (WebSocketDisconnect, RuntimeError) as error:
        raise HTTPException(status_code=409, detail="App disconnected") from error
    finally:
        connection.pending.pop(message_id, None)


@app.websocket("/control/{session_id}")
async def control_websocket(websocket: WebSocket, session_id: str, token: str = Query(...)):
    if not valid_session_id(session_id) or not valid_token(token):
        await websocket.close(code=1008, reason="Invalid session or token")
        return
    if session_id in control_connections:
        await websocket.close(code=1008, reason="Session already connected")
        return
    await websocket.accept()
    connection = ControlConnection(websocket)
    control_connections[session_id] = connection
    log.info("Control connected for session %s", session_id)
    try:
        while True:
            payload = await websocket.receive_json()
            if not isinstance(payload, dict) or payload.get("type") != "speak_result":
                continue
            message_id = payload.get("id")
            playback_status = payload.get("status")
            pending = connection.pending.get(message_id) if isinstance(message_id, str) else None
            if pending is not None and not pending.done() and playback_status in ("played", "failed"):
                pending.set_result(playback_status)
    except (WebSocketDisconnect, ValueError):
        pass
    finally:
        if control_connections.get(session_id) is connection:
            control_connections.pop(session_id, None)
        for pending in connection.pending.values():
            if not pending.done():
                pending.set_result("failed")
        log.info("Control disconnected for session %s", session_id)


def add_event(session_id: str, event: str):
    """Record timestamped event"""
    if session_id not in session_state:
        session_state[session_id] = {
            'events': [],
            'start_time': time.time(),
            'video_frames': 0,
            'audio_frames': 0,
            'silence_samples_sent': 0,
            'real_audio_started': False
        }

    elapsed_ms = (time.time() - session_state[session_id]['start_time']) * 1000
    session_state[session_id]['events'].append((elapsed_ms, event))
    log.info(f"[{session_id[:8]}] +{elapsed_ms:8.1f}ms: {event}")


def reset_media_session(session_id: str):
    """Start fresh frame counters when a camera reconnects with the same session ID."""
    session_state.pop(session_id, None)
    add_event(session_id, "websocket_accepted")


async def timestamped_camera_websocket(
    websocket: WebSocket, session_id: str, sample_rate: int,
    *, video_only: bool = False,
) -> None:
    """Publish both SDK tracks on one timeline using their original PTS values."""
    await websocket.accept()
    reset_media_session(session_id)
    state = session_state[session_id]
    publisher = TimestampedPublisher(
        session_id, sample_rate, MEDIAMTX_RTMP_URL,
        LOG_DIR / f"ffmpeg_{session_id[:8]}_synced.log",
        video_only=video_only,
    )
    manifest = None
    sequence = 0
    try:
        manifest = open(f"/tmp/relay_video_manifest_{session_id[:8]}.jsonl", "w")
        while True:
            data = await websocket.receive_bytes()
            if len(data) < 16:
                log.warning("Short media packet for %s", session_id[:8])
                continue
            stream_type, flags, _, pts_us, payload_len = struct.unpack("<BBHqI", data[:16])
            payload = data[16:]
            if payload_len != len(payload) or stream_type not in (1, 2):
                log.warning("Invalid media packet for %s", session_id[:8])
                continue
            if stream_type == 1:
                state["video_frames"] += 1
                if state["video_frames"] == 1:
                    add_event(session_id, "first_video_frame_received")
                sequence += 1
                manifest.write(json.dumps({
                    "session": session_id, "sequence": sequence,
                    "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
                    "timestamp": pts_us, "isKeyframe": bool(flags & 1),
                }) + "\n")
                manifest.flush()
            else:
                state["audio_frames"] += 1
                if state["audio_frames"] == 1:
                    state["real_audio_started"] = True
                    add_event(session_id, "first_audio_frame_received")
            started = await asyncio.to_thread(publisher.push, stream_type, pts_us, payload)
            if started:
                ffmpeg_processes[session_id] = publisher.process
                add_event(session_id, "timestamped_ffmpeg_started")
    except WebSocketDisconnect:
        log.info("Media WebSocket closed for %s", session_id[:8])
    except Exception:
        log.exception("Timestamped media relay failed for %s", session_id[:8])
        try:
            await websocket.close(code=status.WS_1011_INTERNAL_ERROR,
                                  reason="Timestamped media publisher failed")
        except RuntimeError:
            pass
    finally:
        ffmpeg_processes.pop(session_id, None)
        await asyncio.to_thread(publisher.close)
        if manifest is not None:
            manifest.close()
        add_event(session_id, "cleanup_complete")
        print_session_summary(session_id)


@app.get("/health")
async def health():
    return {"status": "ok", "active_sessions": len(ffmpeg_processes)}


@app.websocket("/media/{session_id}")
async def media_websocket(
    websocket: WebSocket,
    session_id: str,
    token: str = Query(...),
    mode: str = Query("camera"),
    sample_rate: int = Query(48000),
):
    """
    Receive binary video/audio frames and relay to FFmpeg
    """

    if not valid_token(token) or not valid_session_id(session_id):
        await websocket.close(code=1008, reason="Invalid session or token")
        return
    if mode not in ("camera", "video", "audio") or sample_rate not in (16000, 44100, 48000):
        await websocket.close(code=1008, reason="Unsupported media mode or sample rate")
        return
    if mode == "audio":
        await audio_only_websocket(websocket, session_id, sample_rate)
        return

    await timestamped_camera_websocket(websocket, session_id, sample_rate, video_only=mode == "video")

async def audio_only_websocket(websocket: WebSocket, session_id: str, sample_rate: int):
    """Publish an explicitly selected PCM-only session without a video input."""
    await websocket.accept()
    process = None
    stderr_file = None
    frames = 0
    try:
        while True:
            data = await websocket.receive_bytes()
            if len(data) < 16:
                continue
            stream_type, _, _, _, payload_len = struct.unpack('<BBHqI', data[:16])
            payload = data[16:]
            if stream_type != 2 or payload_len != len(payload) or not payload:
                await websocket.close(code=1008, reason="Expected PCM audio frames")
                break
            if process is None:
                stderr_file = (LOG_DIR / f'ffmpeg_{session_id[:8]}_audio.log').open('w')
                process = subprocess.Popen(
                    [
                        'ffmpeg', '-hide_banner', '-loglevel', 'warning',
                        '-f', 's16le', '-ar', str(sample_rate), '-ac', '1', '-i', 'pipe:0',
                        '-map', '0:a:0', '-c:a', 'aac', '-b:a', '96k',
                        '-f', 'flv', MEDIAMTX_RTMP_URL,
                    ],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=stderr_file,
                    bufsize=0,
                )
                ffmpeg_processes[session_id] = process
            await asyncio.to_thread(process.stdin.write, payload)
            frames += 1
    except WebSocketDisconnect:
        pass
    except (BrokenPipeError, OSError) as error:
        log.error("Audio-only relay failed for %s: %s", session_id, error)
    finally:
        if process is not None:
            ffmpeg_processes.pop(session_id, None)
            if process.stdin is not None:
                process.stdin.close()
            try:
                await asyncio.to_thread(process.wait, timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                await asyncio.to_thread(process.wait)
        if stderr_file is not None:
            stderr_file.close()
        log.info("Audio-only session %s ended after %d frames", session_id, frames)


def print_session_summary(session_id: str):
    """Print comprehensive session summary"""
    state = session_state.get(session_id)
    if not state:
        return

    log.info("=" * 70)
    log.info(f"SESSION SUMMARY: {session_id[:8]}")
    log.info("=" * 70)
    log.info(f"Video frames: {state['video_frames']}")
    log.info(f"Audio frames: {state['audio_frames']}")
    log.info(f"Silence samples generated: {state['silence_samples_sent']}")
    log.info(f"Real audio started: {state['real_audio_started']}")
    log.info("")
    log.info("Timeline:")
    for elapsed_ms, event in state['events']:
        log.info(f"  +{elapsed_ms:8.1f}ms: {event}")
    log.info("=" * 70)


if __name__ == "__main__":
    import uvicorn
    log.info("=" * 70)
    log.info("Glasses media relay: source-timestamped camera/audio publishing")
    log.info("=" * 70)
    uvicorn.run(app, host="0.0.0.0", port=8001, log_level="info")
