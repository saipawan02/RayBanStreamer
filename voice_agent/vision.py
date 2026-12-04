"""Capture a camera frame and identify a registered robot skill."""

import base64
import json
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
RELAY_URL = "http://localhost:8001"
RTSP_URL = "rtsp://localhost:8554/glasses"


def capture_frame(session_id: str) -> bytes:
    """Read one live JPEG only when this is the sole media session."""
    try:
        with urlopen(f"{RELAY_URL}/control/media-sessions", timeout=3) as response:
            sessions = json.load(response)["sessions"]
    except (OSError, ValueError, KeyError) as error:
        raise RuntimeError("Could not verify the camera session") from error
    if sessions != [session_id]:
        raise RuntimeError("The active camera stream does not match these glasses")
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp",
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


class VisionMatcher:
    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model

    def identify(self, frame: bytes, skills: list) -> object | None:
        descriptions = "\n".join(
            f"{skill.identifier}: {skill.visual_description}" for skill in skills
        )
        prompt = (
            "Identify the single robot the camera is pointed at from this list. "
            "Reply with exactly one identifier from the list, or NONE when the image "
            "is unclear, several robots are visible, or no listed robot is visible. "
            f"\n{descriptions}"
        )
        payload = {
            "contents": [{"parts": [
                {"text": prompt},
                {"inline_data": {
                    "mime_type": "image/jpeg",
                    "data": base64.b64encode(frame).decode("ascii"),
                }},
            ]}],
        }
        request = Request(
            GEMINI_URL.format(model=self.model), data=json.dumps(payload).encode(), method="POST",
            headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=20) as response:
                result = json.load(response)
        except HTTPError as error:
            raise RuntimeError(f"Gemini vision returned HTTP {error.code}") from error
        except (URLError, TimeoutError) as error:
            raise RuntimeError("Gemini vision is unreachable") from error
        answer = "".join(
            part.get("text", "")
            for candidate in result.get("candidates", [])[:1]
            for part in candidate.get("content", {}).get("parts", [])
        )
        return next((skill for skill in skills if answer.strip() == skill.identifier), None)
