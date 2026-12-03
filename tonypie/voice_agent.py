#!/usr/bin/env python3
"""Laptop voice agent: glasses RTSP audio -> Gemini tools -> TonyPi -> glasses TTS."""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import select
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
RTSP_URL = "rtsp://localhost:8554/glasses"
RELAY_URL = "http://localhost:8001"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
MODEL_PATH = ROOT / "android/app/src/main/assets/model-en-us"
WAKE = re.compile(r"^(?:hey|he)[\s,!.?]+glasses\b[\s,!.?]*", re.IGNORECASE)
PUNCTUATION = re.compile(r"[^a-z0-9 ]+")
SPOKEN_COMMANDS = (
    "connect tony pie",
    "disconnect tony pie",
    "move forward",
    "go forward",
    "move backward",
    "go backward",
    "turn left",
    "turn right",
    "stand",
    "stop",
    "stop robot",
    "wave",
    "what robot is connected",
    "robot status",
)
SPEECH_GRAMMAR = json.dumps(
    [
        "hey glasses",
        *SPOKEN_COMMANDS,
        *(f"hey glasses {item}" for item in SPOKEN_COMMANDS),
        "[unk]",
    ]
)
ACTION_NAMES = {
    "forward": "go_forward",
    "backward": "back_fast",
    "turn_left": "turn_left",
    "turn_right": "turn_right",
    "stand": "stand",
    "wave": "wave",
}
MOVING = {"forward", "backward", "turn_left", "turn_right"}
TOOLS = [
    {
        "type": "function",
        "name": "connect_tonypi",
        "description": "Select and connect to TonyPi.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "disconnect_tonypi",
        "description": "Stop and forget TonyPi.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "robot_action",
        "description": "Perform one allowlisted TonyPi action. Use stand for stop.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": list(ACTION_NAMES),
                }
            },
            "required": ["action"],
        },
    },
    {
        "type": "function",
        "name": "robot_status",
        "description": "Report which robot is selected.",
        "parameters": {"type": "object", "properties": {}},
    },
]


def get_json(url: str, timeout: float = 3) -> dict[str, Any]:
    with urlopen(url, timeout=timeout) as response:
        return json.load(response)


def load_local_env() -> None:
    """Load an ignored, local key file without printing its contents."""
    path = ROOT / "tonypie/.env"
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        if line.startswith("GEMINI_API_KEY=") and not os.environ.get("GEMINI_API_KEY"):
            os.environ["GEMINI_API_KEY"] = line.partition("=")[2].strip().strip("\"'")


def normalize(text: str) -> str:
    return " ".join(PUNCTUATION.sub(" ", text.lower()).split())


class GeminiRouter:
    def __init__(self, api_key: str, model: str):
        if not api_key:
            raise ValueError("Set GEMINI_API_KEY in the environment or tonypie/.env")
        self.api_key = api_key
        self.model = model

    def choose(
        self, command: str, connected: bool
    ) -> tuple[str, dict[str, Any]] | None:
        prompt = (
            "Route this spoken robot request to exactly one declared function. "
            "TonyPi is the only configured robot. Never invent an action. "
            "If the request is unrelated or unclear, do not call a function. "
            f"Current robot: {'TonyPi' if connected else 'none'}. "
            f"Spoken request: {command}"
        )
        payload = {"model": self.model, "store": False, "input": prompt, "tools": TOOLS}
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
        if name not in {tool["name"] for tool in TOOLS} or not isinstance(
            arguments, dict
        ):
            return None
        return name, arguments


class TonyPiTools:
    """The only path from model output to the robot's action HTTP service."""

    def __init__(self, host: str, *, dry_run: bool = False, pulse_seconds: float = 0.8):
        self.host = host
        self.dry_run = dry_run
        self.pulse_seconds = pulse_seconds
        self.connected = False

    def connect_tonypi(self) -> str:
        if self.connected:
            return "TonyPi is already connected."
        if not self.dry_run:
            try:
                with socket.create_connection((self.host, 8082), timeout=2):
                    pass
            except OSError:
                return "I could not reach TonyPi. Check its power and control service."
        self.connected = True
        return "Connected to TonyPi."

    def disconnect_tonypi(self) -> str:
        if not self.connected:
            return "No robot is connected. Please connect to TonyPi first."
        try:
            self._send_action("stand")
        except (OSError, HTTPError, URLError):
            pass
        self.connected = False
        return "Disconnected from TonyPi."

    def robot_status(self) -> str:
        return (
            "TonyPi is connected."
            if self.connected
            else "No robot is connected. Please connect to TonyPi first."
        )

    def _send_action(self, action: str) -> None:
        if action not in ACTION_NAMES:
            raise ValueError("Action is not allowlisted")
        if self.dry_run:
            print(f"DRY RUN TonyPi action: {ACTION_NAMES[action]}", flush=True)
            return
        url = f"http://{self.host}:8082/action/{ACTION_NAMES[action]}"
        with urlopen(url, timeout=3) as response:
            if response.status >= 400:
                raise OSError(f"TonyPi returned HTTP {response.status}")

    def robot_action(self, action: str) -> str:
        if not self.connected:
            return "No robot is connected. Please connect to TonyPi first."
        if not isinstance(action, str) or action not in ACTION_NAMES:
            return "That TonyPi action is not available."
        try:
            if action in MOVING:
                try:
                    self._send_action(action)
                    time.sleep(self.pulse_seconds)
                finally:
                    self._send_action("stand")
            else:
                self._send_action(action)
        except (OSError, HTTPError, URLError):
            self.connected = False
            return "TonyPi did not respond. Please reconnect to the robot."
        phrases = {
            "forward": "Moved TonyPi forward and stopped.",
            "backward": "Moved TonyPi backward and stopped.",
            "turn_left": "Turned TonyPi left and stopped.",
            "turn_right": "Turned TonyPi right and stopped.",
            "stand": "TonyPi is standing still.",
            "wave": "TonyPi is waving.",
        }
        return phrases[action]


class VoiceAgent:
    def __init__(
        self, router: GeminiRouter, robot: TonyPiTools, *, feedback: bool = True
    ):
        self.router = router
        self.robot = robot
        self.feedback = feedback
        self.session_id: str | None = None
        self.wake_until = 0.0
        self.last_command = ""
        self.last_at = 0.0

    def _refresh_session(self) -> None:
        try:
            sessions = get_json(f"{RELAY_URL}/control/sessions").get("sessions", [])
        except (URLError, TimeoutError, ValueError):
            sessions = []
        current = sessions[0] if len(sessions) == 1 else None
        if current != self.session_id:
            self.robot.connected = False
            self.session_id = current
            if current:
                print(f"Glasses session connected: {current}", flush=True)

    def _speak(self, message: str) -> None:
        print(f"AGENT: {message}", flush=True)
        if not self.feedback or not self.session_id:
            return
        request = Request(
            f"{RELAY_URL}/control/{self.session_id}/speak",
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
        elif time.monotonic() < self.wake_until:
            command = spoken
        else:
            return None
        self.wake_until = 0.0
        if not command:
            return None
        now = time.monotonic()
        if command == self.last_command and now - self.last_at < 2:
            return None
        self.last_command, self.last_at = command, now
        print(f"COMMAND: {command}", flush=True)
        if not self.robot.connected and not re.search(
            r"\b(connect|status|connected)\b", command
        ):
            message = "No robot is connected. Please connect to TonyPi first."
            self._speak(message)
            return message
        try:
            # An exact stop command remains available even if Gemini is unavailable.
            choice = (
                ("robot_action", {"action": "stand"})
                if command in ("stop", "stop robot", "stand")
                else (self.router.choose(command, self.robot.connected))
            )
            if choice is None:
                message = "I did not understand that command."
            else:
                name, arguments = choice
                if name == "connect_tonypi" and not arguments:
                    message = self.robot.connect_tonypi()
                elif name == "disconnect_tonypi" and not arguments:
                    message = self.robot.disconnect_tonypi()
                elif name == "robot_status" and not arguments:
                    message = self.robot.robot_status()
                elif name == "robot_action" and set(arguments) == {"action"}:
                    message = self.robot.robot_action(arguments["action"])
                else:
                    message = "That command is not available."
        except (RuntimeError, ValueError) as error:
            print(f"Agent command error: {error}", flush=True)
            message = "I could not process that command."
        self._speak(message)
        return message


def listen_rtsp(agent: VoiceAgent, model_path: Path) -> None:
    try:
        from vosk import KaldiRecognizer, Model
    except ImportError as error:
        raise RuntimeError(
            "Install tonypie/requirements.txt in a Python virtual environment"
        ) from error
    if not model_path.is_dir():
        raise RuntimeError(f"Speech model missing: {model_path}")
    model = Model(str(model_path))
    utterances: queue.Queue[str] = queue.Queue(maxsize=4)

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
        print("Waiting for glasses audio stream...", flush=True)
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        recognizer = KaldiRecognizer(model, 16000, SPEECH_GRAMMAR)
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot-host", default="192.168.1.9")
    parser.add_argument(
        "--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print robot actions without contacting TonyPi",
    )
    parser.add_argument(
        "--no-feedback", action="store_true", help="do not speak to glasses"
    )
    parser.add_argument(
        "--text",
        action="append",
        help="test final transcription without RTSP or Vosk; repeatable",
    )
    args = parser.parse_args()
    load_local_env()
    try:
        router = GeminiRouter(os.environ.get("GEMINI_API_KEY", ""), args.model)
        robot = TonyPiTools(args.robot_host, dry_run=args.dry_run)
        agent = VoiceAgent(router, robot, feedback=not args.no_feedback)
        if args.text:
            for text in args.text:
                agent.handle_transcript(text)
        else:
            listen_rtsp(agent, MODEL_PATH)
    except (ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Agent stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
