"""Loopback command input for the Control Room."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import base64
import os
import socket
import queue
import time
import re
from collections import deque
from pathlib import Path
from threading import Event, Thread

from agent import VoiceAgent, WAKE, STOP_COMMANDS, normalize, record_event


EVENT_LOG_PATH = Path(__file__).resolve().parents[1] / "logs" / "voice-agent-events.jsonl"
# DAT may combine background speech and the wake phrase into one final segment.
PHONE_WAKE = re.compile(r"\b" + WAKE.pattern.removeprefix("^"), WAKE.flags)


def read_events(limit: int = 1000) -> list[dict]:
    if not EVENT_LOG_PATH.is_file():
        return []
    try:
        lines = EVENT_LOG_PATH.read_text(encoding="utf-8").splitlines()[-limit:]
        return [json.loads(line) for line in lines if line.strip()]
    except (OSError, ValueError):
        return []


@contextmanager
def serve_text_commands(agent: VoiceAgent, port: int = 8093):
    transcripts = queue.Queue(maxsize=8)
    seen = deque(maxlen=256)
    pending_frames: dict[str, tuple[Event, list[bytes]]] = {}
    from threading import Lock
    ingress_lock = Lock()

    def dispatch_transcripts():
        while True:
            item = transcripts.get()
            if item is None:
                return
            command, epoch, received_at, frame, identifier = item
            try:
                if time.monotonic() - received_at > 8:
                    record_event("agent_error", {"stage": "phone_transcript", "message": "Expired queued utterance."})
                    # Too old to act on safely, but never drop it silently.
                    agent._speak("Sorry, I was still busy. Please say that again.")
                    continue
                if frame is None and identifier is not None:
                    def wait_frame():
                        with ingress_lock:
                            pending = pending_frames.get(identifier)
                        if pending is None:
                            return None
                        pending[0].wait(4)
                        return pending[1][0] if pending[1] else None
                    agent.handle_command(command, epoch=epoch, source="phone",
                                         frame_wait=wait_frame)
                elif frame is None:
                    agent.handle_command(command, epoch=epoch, source="phone")
                else:
                    agent.handle_command(command, epoch=epoch, source="phone", frame=frame)
            except Exception as error:
                record_event("agent_error", {"stage": "phone_transcript", "error": type(error).__name__})
            finally:
                if identifier is not None:
                    with ingress_lock:
                        pending_frames.pop(identifier, None)
                transcripts.task_done()

    Thread(target=dispatch_transcripts, name="phone-transcripts", daemon=True).start()
    class CommandServer(ThreadingHTTPServer):
        allow_reuse_address = False

        def server_bind(self):
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def do_GET(self) -> None:
            if self.path == "/events":
                self.send_json({"events": read_events()})
                return
            if self.path != "/health":
                self.send_error(404)
                return
            self.send_json({"pid": os.getpid(),
                           "speech_mode": getattr(agent, "speech_mode", "agent"),
                           "speech_backend": getattr(agent, "speech_backend", "unknown"),
                           "speech_model": getattr(agent, "speech_model", "unknown"),
                           "skills": [
                {"name": skill.identifier, "tools": [tool["name"] for tool in skill.tool_schemas]}
                for skill in agent.skills
            ]})

        def do_POST(self) -> None:
            if self.path not in ("/command", "/transcript", "/frame"):
                self.send_error(404)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json({"error": "Send the command as JSON."}, 415)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                limit = 256_000 if self.path in ("/transcript", "/frame") else 8192
                if not 0 < length <= limit:
                    raise ValueError
                body = json.loads(self.rfile.read(length))
            except (OSError, ValueError):
                self.send_json({"error": "Enter a command of up to 1,500 characters."}, 400)
                return
            if self.path == "/frame":
                identifier = body.get("id") if isinstance(body, dict) else None
                encoded = body.get("image_jpeg") if isinstance(body, dict) else None
                try:
                    frame = base64.b64decode(encoded, validate=True) if isinstance(encoded, str) else b""
                except (ValueError, base64.binascii.Error):
                    frame = b""
                if not isinstance(identifier, str) or not 1 <= len(identifier) <= 100 or \
                        not frame.startswith(b"\xff\xd8") or len(frame) > 180_000:
                    self.send_json({"error": "Invalid wake photo."}, 400)
                    return
                with ingress_lock:
                    pending = pending_frames.get(identifier)
                    if pending is not None:
                        pending[1].append(frame)
                        pending[0].set()
                self.send_json({"status": "accepted" if pending else "expired"},
                               202 if pending else 410)
                return
            text = body.get("text") if isinstance(body, dict) else None
            if not isinstance(text, str) or not 0 < len(text.strip()) <= 1500:
                self.send_json({"error": "Enter a command of up to 1,500 characters."}, 400)
                return
            if self.path == "/transcript":
                identifier = body.get("id")
                if not isinstance(identifier, str) or not 1 <= len(identifier) <= 100:
                    self.send_json({"error": "A transcript ID is required."}, 400)
                    return
                if getattr(agent, "speech_mode", "agent") != "agent":
                    self.send_json({"error": "Full agent mode is required."}, 409)
                    return
                with ingress_lock:
                    if identifier in seen:
                        self.send_json({"status": "duplicate"}, 200)
                        return
                    seen.append(identifier)
                    record_event("transcript", {"text": text, "final": True, "source": "meta_dat"})
                    wake = PHONE_WAKE.search(text)
                    frame = None
                    if wake:
                        record_event("wake_detected", {"phrase": "hey glasses", "source": "meta_dat"})
                    encoded = body.get("image_jpeg")
                    if isinstance(encoded, str):
                        try:
                            frame = base64.b64decode(encoded, validate=True)
                            if len(frame) > 180_000 or not frame.startswith(b"\xff\xd8"):
                                raise ValueError("Invalid JPEG")
                        except (ValueError, base64.binascii.Error):
                            self.send_json({"error": "Invalid wake photo."}, 400)
                            return
                    if wake:
                        record_event("wake_frame", {"transcript_id": identifier,
                                                    "image_bytes": len(frame) if frame else 0})
                    activated_text = text[wake.start():] if wake else text
                    # Match the acoustic path's explicit emergency phrases without a wake.
                    emergency = normalize(text) in {"stop robot", "cancel workflow"}
                    command = normalize(text) if emergency else agent.command_from_transcript(activated_text)
                    if command is None:
                        if getattr(agent, "wake_only_pending", False):
                            agent.start_conversation()
                            self.send_json({"status": "conversation_open"}, 202)
                            return
                        self.send_json({"status": "waiting_for_wake"}, 202)
                        return
                    if normalize(command) in STOP_COMMANDS:
                        agent.request_stop(background=True)
                        self.send_json({"status": "accepted"}, 202)
                        return
                    epoch, received_at = agent.command_epoch, time.monotonic()
                    if frame is None:
                        # The photo may arrive while the closing check is still running.
                        pending_frames[identifier] = (Event(), [])
                # Ask outside the lock so an emergency stop never waits for the model.
                if agent.wants_to_end(command):
                    with ingress_lock:
                        pending_frames.pop(identifier, None)
                    if agent.command_epoch == epoch:
                        agent.end_conversation()
                    self.send_json({"status": "conversation_closed"}, 202)
                    return
                try:
                    transcripts.put_nowait((command, epoch, received_at, frame,
                                            identifier if frame is None else None))
                except queue.Full:
                    with ingress_lock:
                        pending_frames.pop(identifier, None)
                    record_event("agent_error", {"stage": "phone_transcript", "message": "Command queue full."})
                    self.send_json({"error": "Command queue full."}, 429)
                    return
                self.send_json({"status": "accepted"}, 202)
                return
            try:
                reply = agent.handle_text(text)
            except ValueError as error:
                self.send_json({"error": str(error)}, 400)
                return
            if reply is None:
                self.send_json({"error": "The agent is busy or just received that command."}, 409)
                return
            self.send_json({"reply": reply})

        def send_json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    try:
        server = CommandServer((os.environ.get("VOICE_AGENT_BIND", "127.0.0.1"), port), Handler)
    except OSError as error:
        raise RuntimeError(f"Control Room port {port} is already occupied or unavailable") from error

    with server:
        thread = Thread(target=server.serve_forever, name="control-room-input", daemon=True)
        thread.start()
        print(f"Control Room text input listening on port {server.server_port}.", flush=True)
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()
            # Never block server shutdown behind an active device command.
            try:
                transcripts.put_nowait(None)
            except queue.Full:
                pass
