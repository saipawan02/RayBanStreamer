"""Glasses voice agent with registered skills and spoken feedback."""

from __future__ import annotations

import base64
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
    "what robot is this", "what is this robot", "which robot is this", "what is this",
    "who is this", "what can this robot do", "tell me about this robot",
    "what can it do", "can this robot wave",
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

    def route(self, command: str, skills, *, connected: str | None, frame: bytes | None) -> dict | None:
        identifiers = [skill.identifier for skill in skills]
        actions = sorted({
            action
            for skill in skills for tool in skill.tool_schemas
            if tool["name"] == "robot_action"
            for action in tool["parameters"]["properties"]["action"]["enum"]
        })
        descriptions = "\n".join(
            f"{skill.identifier}: {skill.visual_description}. {skill.instructions}"
            for skill in skills
        )
        prompt = (
            "Call route_robot_request exactly once. Match the spoken request to a registered robot "
            "and an allowed action. If an image is supplied, identify one robot from that image; "
            "use target none "
            "if it is absent, unclear, or multiple robots are visible. For any question about the "
            "identified robot, use intent question and give a brief factual answer based only on "
            "the registered description and actions. Do not claim an action was performed. "
            "If no image is supplied, use the connected robot context and do not assume another robot. "
            f"Connected robot: {connected or 'none'}. Spoken request: {command}. "
            f"Registered robots:\n{descriptions}"
        )
        inputs: list[dict] = [{"type": "text", "text": prompt}]
        if frame is not None:
            inputs.append({
                "type": "image", "data": base64.b64encode(frame).decode("ascii"),
                "mime_type": "image/jpeg",
            })
        payload = {
            "model": self.model, "store": False, "input": inputs,
            "tools": [{
                "type": "function", "name": "route_robot_request",
                "description": "Identify the robot and route the user's command or question",
                "parameters": {"type": "object", "properties": {
                    "target": {"type": "string", "enum": [*identifiers, "none"]},
                    "intent": {"type": "string", "enum": ["action", "question", "unknown"]},
                    "action": {"type": "string", "enum": [*actions, "none"]},
                    "answer": {"type": "string"},
                }, "required": ["target", "intent", "action", "answer"]},
            }],
        }
        request = Request(
            GEMINI_URL, data=json.dumps(payload).encode(), method="POST",
            headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=20) as response:
                result = json.load(response)
        except HTTPError as error:
            raise RuntimeError(f"Gemini API returned HTTP {error.code}") from error
        except (URLError, TimeoutError) as error:
            raise RuntimeError("Gemini API is unreachable") from error
        calls = [step for step in result.get("steps", []) if step.get("type") == "function_call"]
        if len(calls) != 1 or calls[0].get("name") != "route_robot_request":
            return None
        arguments = calls[0].get("arguments")
        return arguments if isinstance(arguments, dict) else None

class VoiceAgent:
    def __init__(
        self, router: GeminiRouter, skills, *, feedback: bool = True,
        frame_capture=capture_frame,
    ):
        self.router = router
        self.skills = list(skills) if isinstance(skills, (list, tuple)) else [skills]
        self.skill = self.skills[0] if len(self.skills) == 1 else None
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

    def _skill_for_command(self, command: str):
        """Select a registered skill from a direct phrase when no visual skill is active."""
        if self.skill is not None and len(self.skills) == 1:
            return self.skill
        for skill in self.skills:
            if command in skill.phrases:
                return skill
        for skill in self.skills:
            if any(phrase in command for phrase in skill.phrases if len(phrase) > 5):
                return skill
        return self.skill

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
            connected = next((skill for skill in self.skills if skill.connected), None)
            local = (connected or self.skill).local_choice(command) if (connected or self.skill) else None
            direct_skill = next(
                (
                    skill for skill in self.skills
                    if skill.identifier == "cast_projector" and skill.local_choice(command)
                ),
                None,
            )
            if direct_skill:
                self.skill = direct_skill
                message = direct_skill.execute(*direct_skill.local_choice(command))
            elif local and local[0] in {"connect_tonypi", "disconnect_tonypi"}:
                message = (connected or self.skill).execute(*local)
            elif local and local[0] == "robot_action" and local[1] == {"action": "stand"}:
                message = connected.execute(*local) if connected else "No robot is connected."
            elif command in ("robot status", "what robot is connected") and connected:
                message = connected.execute("robot_status", {})
            else:
                frame = None
                if connected is None or command in IDENTIFY_COMMANDS:
                    try:
                        frame = self.frame_capture(self.session_id or "")
                    except RuntimeError:
                        message = "I need a live camera view to identify the robot."
                        self._speak(message)
                        return message
                decision = self.router.route(
                    command, self.skills, connected=connected.identifier if connected else None,
                    frame=frame,
                )
                target = decision.get("target") if decision else None
                selected = next((skill for skill in self.skills if skill.identifier == target), None)
                if selected is None or (connected and selected is not connected):
                    message = "I'm not sure which robot you mean. Point the glasses at it and try again."
                elif decision.get("intent") == "action" and decision.get("action") in {
                    action for tool in selected.tool_schemas if tool["name"] == "robot_action"
                    for action in tool["parameters"]["properties"]["action"]["enum"]
                }:
                    self.skill = selected
                    message = selected.execute("robot_action", {"action": decision["action"]})
                elif decision.get("intent") == "question":
                    self.skill = selected
                    if not selected.connected:
                        connection = selected.start()
                        if not selected.connected:
                            message = connection
                        else:
                            answer = decision.get("answer", "").strip()[:160]
                            message = f"{answer or f'That is {selected.identifier}.'} Connected to {selected.identifier}."
                    else:
                        message = decision.get("answer", "").strip()[:160] or f"That is {selected.identifier}."
                else:
                    message = "I did not understand that command."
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
