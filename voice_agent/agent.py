"""Glasses voice agent with registered skills and spoken feedback."""

from __future__ import annotations

import json
import os
import queue
import re
import select
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from vision import capture_frame

ROOT = Path(__file__).resolve().parents[1]
RTSP_URL = "rtsp://localhost:8554/glasses"
RELAY_URL = "http://localhost:8001"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
MODEL_PATH = ROOT / "android/app/src/main/assets/model-en-us"
WAKE = re.compile(r"^(?:hey|he)[\s,!.?]+glasses\b[\s,!.?]*", re.IGNORECASE)
WAKE_START = re.compile(r"^(?:hey|he)[\s,!.?]*$", re.IGNORECASE)
GLASSES_PREFIX = re.compile(r"^glasses\b[\s,!.?]*", re.IGNORECASE)
PUNCTUATION = re.compile(r"[^a-z0-9 ]+")
START_VISUAL_COMMANDS = (
    "start this robot", "start the robot", "start robot", "connect this robot",
)
IDENTIFY_COMMANDS = (
    "what robot is this", "what is this robot", "which robot is this",
)
VISUAL_COMMANDS = START_VISUAL_COMMANDS + IDENTIFY_COMMANDS


def get_json(url: str, timeout: float = 3) -> dict[str, Any]:
    with urlopen(url, timeout=timeout) as response:
        return json.load(response)


def load_local_env() -> None:
    """Load an ignored, local key file without printing its contents."""
    path = Path(__file__).resolve().parent / ".env"
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        name, separator, value = line.partition("=")
        if separator and name in {"GEMINI_API_KEY", "TONYPI_SSH_PASSWORD"} and not os.environ.get(name):
            os.environ[name] = value.strip().strip("\"'")


def normalize(text: str) -> str:
    return " ".join(PUNCTUATION.sub(" ", text.lower()).split())


class GeminiRouter:
    def __init__(self, api_key: str, model: str):
        if not api_key:
            raise ValueError("Set GEMINI_API_KEY in the environment or voice_agent/.env")
        self.api_key = api_key
        self.model = model

    def choose(
        self, command: str, skill
    ) -> tuple[str, dict[str, Any]] | None:
        prompt = (
            f"Skill instructions:\n{skill.instructions}\n"
            f"Skill context: {skill.context}. "
            f"Spoken request: {command}"
        )
        payload = {
            "model": self.model, "store": False, "input": prompt,
            "tools": skill.tool_schemas,
        }
        request = Request(
            GEMINI_URL,
            data=json.dumps(payload).encode(),
            method="POST",
            headers={
                "x-goog-api-key": self.api_key,
                "Content-Type": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=20) as response:
                result = json.load(response)
        except HTTPError as error:
            raise RuntimeError(f"Gemini API returned HTTP {error.code}") from error
        except (URLError, TimeoutError) as error:
            raise RuntimeError("Gemini API is unreachable") from error
        calls = [
            step
            for step in result.get("steps", [])
            if step.get("type") == "function_call"
        ]
        if len(calls) != 1:
            return None
        call = calls[0]
        name, arguments = call.get("name"), call.get("arguments", {})
        if name not in {tool["name"] for tool in skill.tool_schemas} or not isinstance(
            arguments, dict
        ):
            return None
        return name, arguments


class VoiceAgent:
    def __init__(
        self, router: GeminiRouter, skills, *, feedback: bool = True,
        vision=None, frame_capture=capture_frame,
    ):
        self.router = router
        self.skills = list(skills) if isinstance(skills, (list, tuple)) else [skills]
        self.skill = self.skills[0] if len(self.skills) == 1 else None
        self.vision = vision
        self.frame_capture = frame_capture
        self.feedback = feedback
        self.feedback_queue: queue.Queue[tuple[str, str]] = queue.Queue(maxsize=8)
        if feedback:
            threading.Thread(target=self._deliver_feedback, daemon=True).start()
        phrases = [phrase for skill in self.skills for phrase in skill.phrases]
        phrases += VISUAL_COMMANDS
        self.speech_grammar = json.dumps(["hey glasses", *phrases,
            *(f"hey glasses {phrase}" for phrase in phrases), "[unk]"])
        self.session_id: str | None = None
        self.wake_until = 0.0
        self.wake_prefix_until = 0.0
        self.last_command = ""
        self.last_at = 0.0

    def _refresh_session(self) -> None:
        try:
            sessions = get_json(f"{RELAY_URL}/control/sessions").get("sessions", [])
        except (URLError, TimeoutError, ValueError):
            sessions = []
        current = sessions[0] if len(sessions) == 1 else None
        if current != self.session_id:
            for skill in self.skills:
                skill.reset()
            self.skill = self.skills[0] if len(self.skills) == 1 else None
            self.session_id = current
            if current:
                print(f"Glasses session connected: {current}", flush=True)

    def _speak(self, message: str) -> None:
        print(f"AGENT: {message}", flush=True)
        if not self.feedback or not self.session_id:
            return
        try:
            self.feedback_queue.put_nowait((self.session_id, message))
        except queue.Full:
            print("Glasses feedback queue full; dropping reply", flush=True)

    def _deliver_feedback(self) -> None:
        while True:
            session_id, message = self.feedback_queue.get()
            try:
                self._send_feedback(session_id, message)
            finally:
                self.feedback_queue.task_done()

    def _send_feedback(self, session_id: str, message: str) -> None:
        request = Request(
            f"{RELAY_URL}/control/{session_id}/speak",
            data=json.dumps({"text": message}).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=50) as response:
                result = json.load(response)
            print(f"Glasses feedback: {result.get('status', 'unknown')}", flush=True)
        except (HTTPError, URLError, TimeoutError, ValueError) as error:
            print(f"Glasses feedback failed: {error}", flush=True)

    def handle_transcript(self, transcript: str) -> str | None:
        """Run at most one tool for a final transcription; partials never reach here."""
        self._refresh_session()
        if not self.session_id and self.feedback:
            return None
        spoken = normalize(transcript)
        wake_match = WAKE.match(transcript.strip())
        if wake_match:
            command = normalize(transcript[wake_match.end() :])
            self.wake_until = time.monotonic() + 3
            if not command:
                return None
        elif WAKE_START.fullmatch(transcript.strip()):
            self.wake_prefix_until = time.monotonic() + 3
            return None
        elif time.monotonic() < self.wake_prefix_until and (
            glasses_match := GLASSES_PREFIX.match(transcript.strip())
        ):
            command = normalize(transcript[glasses_match.end() :])
            self.wake_until = time.monotonic() + 3
            if not command:
                return None
        elif time.monotonic() < self.wake_until:
            command = spoken
        else:
            return None
        self.wake_until = 0.0
        self.wake_prefix_until = 0.0
        if not command:
            return None
        now = time.monotonic()
        if command == self.last_command and now - self.last_at < 2:
            return None
        self.last_command, self.last_at = command, now
        print(f"COMMAND: {command}", flush=True)
        try:
            if command in VISUAL_COMMANDS:
                if self.vision is None:
                    message = "Camera identification is unavailable."
                else:
                    frame = self.frame_capture(self.session_id or "")
                    selected = self.vision.identify(frame, self.skills)
                    if selected is None:
                        message = "I could not identify one registered robot. Please point at it and try again."
                    else:
                        self.skill = selected
                        if command in IDENTIFY_COMMANDS:
                            message = f"That is {selected.identifier}."
                        else:
                            message = selected.start()
                self._speak(message)
                return message
            if self.skill is None:
                message = "Please show me the robot and say start this robot."
                self._speak(message)
                return message
            # An exact stop command remains available even if Gemini is unavailable.
            choice = self.skill.local_choice(command) or self.router.choose(command, self.skill)
            if choice is None:
                message = "I did not understand that command."
            else:
                name, arguments = choice
                message = self.skill.execute(name, arguments)
        except (RuntimeError, ValueError) as error:
            print(f"Agent command error: {error}", flush=True)
            message = "I could not process that command."
        self._speak(message)
        return message


def listen_rtsp(agent: VoiceAgent, model_path: Path) -> None:
    try:
        from vosk import KaldiRecognizer, Model, SetLogLevel
    except ImportError as error:
        raise RuntimeError(
            "Install voice_agent/requirements.txt in a Python virtual environment"
        ) from error
    if not model_path.is_dir():
        raise RuntimeError(f"Speech model missing: {model_path}")
    SetLogLevel(-1)
    model = Model(str(model_path))
    utterances: queue.Queue[str] = queue.Queue(maxsize=4)
    last_wait_notice = 0.0

    def dispatch_commands() -> None:
        while True:
            transcript = utterances.get()
            try:
                agent.handle_transcript(transcript)
            except Exception as error:  # noqa: BLE001 keep capture alive after tool failures
                print(f"Agent worker failed: {error}", file=sys.stderr, flush=True)
            finally:
                utterances.task_done()

    threading.Thread(target=dispatch_commands, daemon=True).start()
    while True:
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
            "-i",
            RTSP_URL,
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ]
        now = time.monotonic()
        if now - last_wait_notice >= 30:
            print("Waiting for glasses audio stream...", flush=True)
            last_wait_notice = now
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        recognizer = KaldiRecognizer(model, 16000, agent.speech_grammar)
        try:
            assert process.stdout is not None
            while process.poll() is None:
                if not select.select([process.stdout], [], [], 2)[0]:
                    continue
                audio = os.read(process.stdout.fileno(), 4000)
                if not audio:
                    break
                if recognizer.AcceptWaveform(audio):
                    text = json.loads(recognizer.Result()).get("text", "")
                    if text:
                        print(f"TRANSCRIPT: {text}", flush=True)
                        try:
                            utterances.put_nowait(text)
                        except queue.Full:
                            print("Command queue full; dropping utterance", flush=True)
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait()
            final_text = json.loads(recognizer.FinalResult()).get("text", "")
            if final_text:
                print(f"TRANSCRIPT: {final_text}", flush=True)
                try:
                    utterances.put_nowait(final_text)
                except queue.Full:
                    print("Command queue full; dropping final utterance", flush=True)
        time.sleep(2)
