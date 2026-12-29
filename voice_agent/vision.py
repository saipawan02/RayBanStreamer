"""Capture a camera frame and identify a registered robot skill."""

import json
import os
import subprocess
import threading
import time
from urllib.request import urlopen

RTSP_URL = os.environ.get("GLASSES_RTSP_URL", "rtsp://localhost:8554/glasses")


def relay_url() -> str:
    return os.environ.get("RELAY_URL", "http://192.168.1.32:8001").rstrip("/")


class FrameCache:
    """Keep only the newest JPEG from the active RTSP camera session."""

    def __init__(self, max_age: float = 1.5):
        self.max_age = max_age
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.session_id: str | None = None
        self.frame = b""
        self.received_at = 0.0
        self.process: subprocess.Popen | None = None
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    @staticmethod
    def _media_session() -> str | None:
        try:
            with urlopen(f"{relay_url()}/control/media-sessions", timeout=2) as response:
                sessions = json.load(response).get("sessions", [])
            return sessions[0] if len(sessions) == 1 else None
        except (OSError, ValueError):
            return None

    def _run(self) -> None:
        while not self.stopped.is_set():
            session_id = self._media_session()
            if not session_id:
                self.stopped.wait(0.5)
                continue
            command = [
                os.environ.get("FFMPEG_PATH", "ffmpeg"), "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp",
                "-i", RTSP_URL, "-map", "0:v:0", "-vf", "fps=2", "-q:v", "5",
                "-f", "mjpeg", "pipe:1",
            ]
            try:
                self.process = subprocess.Popen(
                    command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
                )
                assert self.process.stdout is not None
                buffer = b""
                checked_at = time.monotonic()
                while not self.stopped.is_set() and self.process.poll() is None:
                    chunk = os.read(self.process.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    buffer += chunk
                    while (start := buffer.find(b"\xff\xd8")) >= 0 and (
                        end := buffer.find(b"\xff\xd9", start + 2)
                    ) >= 0:
                        jpeg = buffer[start:end + 2]
                        buffer = buffer[end + 2:]
                        with self.lock:
                            self.session_id = session_id
                            self.frame = jpeg
                            self.received_at = time.monotonic()
                    if len(buffer) > 1_000_000:
                        buffer = buffer[-2:]
                    if time.monotonic() - checked_at >= 2:
                        checked_at = time.monotonic()
                        if self._media_session() != session_id:
                            break
            except OSError:
                pass
            finally:
                if self.process is not None:
                    if self.process.poll() is None:
                        self.process.terminate()
                    self.process.wait()
                    self.process = None
            self.stopped.wait(0.5)

    def get(self, session_id: str) -> bytes:
        if self._media_session() != session_id:
            raise RuntimeError("The camera stream does not match these glasses")
        with self.lock:
            if self.session_id != session_id or time.monotonic() - self.received_at > self.max_age:
                raise RuntimeError("A recent camera frame is unavailable")
            return self.frame

    def close(self) -> None:
        self.stopped.set()
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
        self.worker.join(timeout=3)


def capture_frame(session_id: str) -> bytes:
    """Read one live JPEG only when this is the sole media session."""
    try:
        with urlopen(f"{relay_url()}/control/media-sessions", timeout=3) as response:
            sessions = json.load(response)["sessions"]
    except (OSError, ValueError, KeyError) as error:
        raise RuntimeError("Could not verify the camera session") from error
    if sessions != [session_id]:
        raise RuntimeError("The active camera stream does not match these glasses")
    command = [
        os.environ.get("FFMPEG_PATH", "ffmpeg"), "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp",
        "-skip_frame", "nokey",
        "-i", RTSP_URL, "-map", "0:v:0", "-frames:v", "1",
        "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
    ]
    try:
        result = subprocess.run(command, capture_output=True, timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("Could not capture a current camera frame") from error
    if result.returncode or not result.stdout.startswith(b"\xff\xd8"):
        raise RuntimeError("Camera video is unavailable")
    return result.stdout
