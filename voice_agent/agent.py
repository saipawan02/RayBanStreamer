"""Glasses voice agent with registered skills and spoken feedback."""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import unicodedata
from collections import deque
from pathlib import Path
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from jsonschema import Draft202012Validator

from prompt import SYSTEM_PROMPT, named_visual_targets, skill_catalog
from skills.registry import index_tools
from vision import capture_frame
from vision_references import reference_parts
from workflow import ExecutionFlow, ToolFailure, ToolFramesResult, ToolImageResult, TransientModelError

ROOT = Path(__file__).resolve().parents[1]
RTSP_URL = os.environ.get("GLASSES_RTSP_URL", "rtsp://localhost:8554/glasses")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
EVENT_LOG_PATH = ROOT / "logs" / "voice-agent-events.jsonl"
WAKE = re.compile(r"^(?:hey|he)[\s,!.?]+glasses\b[\s,!.?]*", re.IGNORECASE)
WAKE_START = re.compile(r"^(?:hey|he)[\s,!.?]*$", re.IGNORECASE)
GLASSES_PREFIX = re.compile(r"^glasses\b[\s,!.?]*", re.IGNORECASE)
PUNCTUATION = re.compile(r"[^a-z0-9 ]+")
STOP_COMMANDS = frozenset({"stop", "stop robot", "cancel workflow", "stop workflow"})
RECENT_VIEW_SECONDS = 180


def relay_url() -> str:
    """Return the relay address after local .env settings have been loaded."""
    return os.environ.get("RELAY_URL", "http://192.168.1.32:8001").rstrip("/")


def get_json(url: str, timeout: float = 3) -> dict[str, Any]:
    with urlopen(url, timeout=timeout) as response:
        return json.load(response)


def load_local_env() -> dict[str, str]:
    """Read local settings, with process environment taking precedence."""
    path = Path(__file__).resolve().parent / ".env"
    settings = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, separator, value = line.partition("=")
            name = name.strip()
            if separator and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                settings[name] = value.strip().strip("\"'")
    settings.update(os.environ)
    return settings


def normalize(text: str) -> str:
    return " ".join(PUNCTUATION.sub(" ", text.lower()).split())


def record_event(kind: str, data: dict[str, Any]) -> None:
    """Append a small dashboard-safe event without interrupting the voice agent."""
    try:
        EVENT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with EVENT_LOG_PATH.open("a", encoding="utf-8") as output:
            output.write(json.dumps({"ts": time.time() * 1000, "kind": kind, "data": data}) + "\n")
    except OSError:
        pass


def trace_value(value: Any) -> Any:
    """Keep readable tool data while excluding credentials and binary payloads."""
    if isinstance(value, bytes):
        return {"binary_bytes": len(value)}
    if isinstance(value, (ToolImageResult, ToolFramesResult)):
        if isinstance(value, ToolImageResult):
            return {"text": value.text, "image_bytes": len(value.jpeg)}
        return {"text": value.text, "frames": [
            {"label": label, "image_bytes": len(jpeg)} for label, jpeg in value.frames]}
    if isinstance(value, dict):
        return {key: "[redacted]" if re.search(
            r"password|secret|token|api.?key|authorization", str(key), re.I,
        ) else trace_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [trace_value(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class GeminiError(RuntimeError):
    """A routing failure with a short message suitable for spoken feedback."""


class TransientGeminiError(GeminiError, TransientModelError):
    """A temporary failure from the Gemini provider."""


class CameraUnavailable(RuntimeError):
    """A recent frame could not be acquired for the active glasses."""


def clean_agent_text(message: str) -> str:
    """Remove Markdown and decorative marks from user-facing replies."""
    plain = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", message)
    plain = re.sub(r"(?m)^\s*(?:#{1,6}\s+|>\s+|[-*•]\s+|\d+[.)]\s+)", "", plain)
    plain = plain.replace("_", " ")
    plain = re.sub(r"[*`~#|•]+", "", plain)
    plain = re.sub(r"(?<!\w)-(?=\d)", "minus ", plain)
    plain = re.sub(r"(?<=\d)-(?=\d)", " to ", plain)
    plain = re.sub(r"(?<=\d)[–—−](?=\d)", " to ", plain)
    plain = re.sub(r"[—–−-]", " ", plain)
    plain = plain.replace("→", " to ").replace("·", " ")
    plain = "".join(" " if unicodedata.category(char).startswith("S") else char
                    for char in plain if char not in {"\ufe0f", "\u200d"})
    plain = re.sub(r"[ \t]+", " ", plain)
    plain = re.sub(r" *\n *", "\n", plain)
    return re.sub(r"\n{3,}", "\n\n", plain).strip()


def limit_agent_words(message: str, maximum: int = 49) -> str:
    """Bound every final reply sent to the user or glasses."""
    words = message.split()
    if len(words) <= maximum:
        return message
    shortened = " ".join(words[:maximum]).rstrip(" ,;:")
    return shortened if shortened.endswith((".", "!", "?")) else shortened + "."


def console_safe(message: str) -> str:
    """Keep console logging from blocking feedback on restricted encodings."""
    encoding = sys.stdout.encoding or "utf-8"
    return message.encode(encoding, errors="backslashreplace").decode(encoding)


def spoken_reply(message: str) -> str:
    """Speak the same concise answer shown in the control room."""
    plain = re.sub(
        r"\bat IP\s+`?(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?`?", "", message,
        flags=re.IGNORECASE,
    )
    plain = re.sub(r"https?://\S+|\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b", "", plain)
    plain = clean_agent_text(plain)
    plain = re.sub(r"\b[a-z]+(?:_[a-z]+)+\b", "the action", plain)
    plain = re.sub(r"\s*[-•]\s+", "; ", plain)
    lines = [re.sub(r"\s+([.!?])", r"\1", " ".join(line.split()).strip(" ,;:"))
             for line in plain.splitlines() if line.strip()]
    plain = ", ".join(lines)
    plain = re.sub(r"([.!?]), (?=\w)", r"\1 ", plain)
    plain = re.sub(r"\s+([.!?])", r"\1", plain)
    if re.search(r"\b(?:TimeoutError|HTTP Error|Traceback|urlopen error)\b", plain):
        return "I couldn't confirm that action. Please try again."
    if not plain:
        return "I couldn't confirm the result."
    plain = re.sub(r"\bTonyPi\b", "Tony Pie", plain, flags=re.IGNORECASE)
    plain = limit_agent_words(plain)
    if len(plain) > 300:
        prefix = plain[:299]
        last_space = prefix.rfind(" ")
        plain = (prefix[:last_space] if last_space > 180 else prefix).rstrip(" ,;:") + "."
    return plain if plain.endswith((".", "!", "?")) else plain + "."


def visual_skill(skill) -> bool:
    return bool(getattr(skill, "visually_identifiable", False)
                or getattr(skill, "vision_tools", ()))


def previous_turn_steps(turns: tuple[tuple[str, str], ...]) -> list[dict]:
    """Model history for completed user/agent turns, excluding all tool exchanges."""
    steps = []
    for command, reply in turns:
        steps.append({"type": "user_input", "content": [{"type": "text", "text": command}]})
        steps.append({"type": "model_output", "content": [{"type": "text", "text": reply}]})
    return steps


class GeminiRouter:
    def __init__(self, api_key: str, model: str, thinking_level: str = "high"):
        if not api_key:
            raise ValueError("Set GEMINI_API_KEY in the environment or voice_agent/.env")
        if thinking_level not in {"minimal", "low", "medium", "high"}:
            raise ValueError("Invalid GEMINI_THINKING_LEVEL")
        self.api_key = api_key
        self.model = model.removeprefix("models/")
        self.thinking_level = thinking_level

    def route(
        self, command: str, skills, *, connected: str | None, frame: bytes | None,
        history: list[dict] | None = None, timeout: float = 30,
        recent_view: str | None = None, glasses_available: bool = True,
        recent_turns: tuple[tuple[str, str], ...] = (),
    ) -> dict | None:
        tools = [schema for skill in skills for schema in skill.tool_schemas]
        visual = [skill.identifier for skill in skills if visual_skill(skill)]
        named_targets = named_visual_targets(command, skills)
        if visual and not named_targets and (glasses_available or frame is not None):
            tools.append({
                "type": "function",
                "name": "identify_device",
                "description": "Identify one clearly visible registered robot in the current glasses frame. "
                               "Use unclear if no single robot can be identified.",
                "parameters": {"type": "object", "properties": {
                    "target": {"type": "string", "enum": [*visual, "unclear"]},
                    "answer": {"type": "string"},
                }, "required": ["target", "answer"]},
            })
            if glasses_available:
                tools.append({
                    "type": "function", "name": "request_camera_view",
                    "description": "Read a fresh frame from the user's glasses camera.",
                    "parameters": {"type": "object", "properties": {}},
                })
        descriptions = skill_catalog(skills)
        streams = ", ".join(
            resource["name"] for skill in skills
            for resource in getattr(skill, "stream_resources", ()) if resource.get("name")
        )
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            f"Connected visual device: {connected or 'none'} (connection state is not target selection).\n"
            f"Robots named in this request: {', '.join(named_targets) or 'none'}. "
            "Use a named robot's tools for its robot requests.\n"
            f"Most recent camera viewpoint: {recent_view or 'none'}. "
            "This identifies the source of the previous view, not a current image.\n"
            f"Glasses camera available: {glasses_available}.\n"
            f"Published stream names: {streams or 'none'}.\nRegistered skills:\n{descriptions}"
        )
        inputs: list[dict] = [{"type": "text", "text": command}]
        if frame is not None and not named_targets:
            if visual and not named_targets:
                inputs.append({"type": "text", "text": "Current glasses frame to identify:"})
            inputs.append({
                "type": "image", "data": base64.b64encode(frame).decode("ascii"),
                "mime_type": "image/jpeg",
            })
            if visual and not named_targets:
                inputs.extend(reference_parts(skills))
        steps_input = history or [*previous_turn_steps(recent_turns),
                                  {"type": "user_input", "content": inputs}]
        payload = {
            "model": self.model, "store": False, "input": steps_input,
            "system_instruction": prompt, "tools": tools,
            "generation_config": {"thinking_level": self.thinking_level},
        }
        request = Request(
            GEMINI_URL, data=json.dumps(payload).encode(), method="POST",
            headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=max(0.1, min(timeout, 30))) as response:
                result = json.load(response)
        except HTTPError as error:
            detail = {
                400: "Gemini rejected the request. Check the model and thinking level.",
                401: "Gemini rejected the API credentials.",
                403: "Gemini denied access. Check the API key and project permissions.",
                404: "Gemini could not find the configured model.",
                429: "Gemini is rate limited. Try again shortly.",
            }.get(error.code, f"Gemini returned HTTP {error.code}.")
            if error.code in {502, 503, 504}:
                raise TransientGeminiError(detail) from error
            raise GeminiError(detail) from error
        except TimeoutError as error:
            raise TransientGeminiError("Gemini took too long to respond. Try again.") from error
        except (OSError, URLError) as error:
            raise GeminiError("I could not reach Gemini. Check the internet connection.") from error
        except ValueError as error:
            raise GeminiError("Gemini returned an unreadable response.") from error
        steps = result.get("steps", [])
        calls = [step for step in steps if step.get("type") == "function_call"]
        progress = " ".join(
            part["text"] for step in steps if step.get("type") == "model_output"
            for part in step.get("content", []) if part.get("type") == "text" and part.get("text")
        ).strip()
        if calls:
            if any(not isinstance(call.get("id"), str) or not call["id"] for call in calls):
                raise GeminiError("Gemini returned a tool call without a call ID.")
            continuation = [*steps_input, *steps]
            if len(calls) == 1:
                return {**calls[0], "history": continuation, "progress": progress}
            return {"calls": calls, "history": continuation, "progress": progress}
        return {"answer": progress} if progress else None


class QwenRouter(GeminiRouter):
    """OpenAI-compatible chat completions with the same workflow contract."""

    def __init__(self, url: str, model: str, api_key: str = "", max_tokens: int = 512,
                 image_max_dimension: int = 768, reasoning_effort: str = "none"):
        if not url.startswith(("http://", "https://")):
            raise ValueError("QWEN_URL must be an HTTP(S) chat completions URL")
        if not 128 <= max_tokens <= 2048:
            raise ValueError("QWEN_MAX_TOKENS must be between 128 and 2048")
        if not 256 <= image_max_dimension <= 1600:
            raise ValueError("QWEN_IMAGE_MAX_DIM must be between 256 and 1600")
        self.url = url
        self.model = model
        self.api_key = api_key
        self.max_tokens = max_tokens
        self.image_max_dimension = image_max_dimension
        self.reasoning_effort = reasoning_effort.strip()
        self.thinking_level = "provider default"

    @staticmethod
    def _parts(parts: list[dict]) -> list[dict]:
        converted = []
        for part in parts:
            if part.get("type") == "text":
                converted.append({"type": "text", "text": part["text"]})
            elif part.get("type") == "image":
                converted.append({"type": "image_url", "image_url": {
                    "url": f"data:{part.get('mime_type', 'image/jpeg')};base64,{part['data']}"
                }})
        return converted

    def _model_image(self, image: bytes | None) -> bytes | None:
        if image is None:
            return None
        try:
            import cv2
            import numpy as np
        except ImportError:
            return image

        try:
            decoded = cv2.imdecode(np.frombuffer(image, dtype=np.uint8), cv2.IMREAD_COLOR)
            if decoded is None:
                return image
            height, width = decoded.shape[:2]
            scale = min(1.0, self.image_max_dimension / max(height, width))
            if scale < 1.0:
                decoded = cv2.resize(decoded, (round(width * scale), round(height * scale)),
                                     interpolation=cv2.INTER_AREA)
            encoded = cv2.imencode(".jpg", decoded, [cv2.IMWRITE_JPEG_QUALITY, 70])[1]
            return encoded.tobytes()
        except (ValueError, cv2.error):
            return image

    @staticmethod
    def _compact_text(value: str, limit: int = 6000) -> str:
        if len(value) <= limit:
            return value
        return value[:4200] + "\n...[tool result shortened]...\n" + value[-1600:]

    @staticmethod
    def _json_object(text: str) -> dict | None:
        start = text.find("{")
        if start < 0:
            return None
        try:
            value, _ = json.JSONDecoder().raw_decode(text, start)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def _complete(self, payload: dict, timeout: float, *, stage: str = "completion") -> dict:
        started = time.monotonic()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = Request(self.url, data=json.dumps(payload).encode(), method="POST",
                          headers=headers)
        try:
            with urlopen(request, timeout=max(0.1, min(timeout, 90))) as response:
                result = json.load(response)
        except HTTPError as error:
            server_detail = error.read(2048).decode("utf-8", errors="replace").strip()
            server_detail = server_detail.encode("ascii", errors="replace").decode("ascii")
            detail = (f"Qwen returned HTTP {error.code}: {server_detail[:400]}"
                      if server_detail else f"Qwen returned HTTP {error.code}.")
            if error.code == 400 and "reasoning_effort" in payload:
                retry_payload = dict(payload)
                retry_payload.pop("reasoning_effort", None)
                record_event("model_log", {
                    "level": "warning", "message":
                    "Qwen rejected reasoning_effort, retrying without it",
                })
                return self._complete(retry_payload, timeout, stage=stage)
            if error.code in {429, 502, 503, 504}:
                raise TransientGeminiError(detail) from error
            raise GeminiError(detail) from error
        except TimeoutError as error:
            raise TransientGeminiError("Qwen took too long to respond.") from error
        except (OSError, URLError) as error:
            raise GeminiError("I could not reach Qwen. Check QWEN_URL and the network.") from error
        except ValueError as error:
            raise GeminiError("Qwen returned an unreadable response.") from error
        usage = result.get("usage")
        if isinstance(usage, dict):
            record_event("model_usage", {
                "provider": "qwen", "model": self.model, "stage": stage,
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens"),
                "duration_ms": round((time.monotonic() - started) * 1000),
            })
        choices = result.get("choices") or []
        if not choices:
            raise GeminiError("Qwen returned no choices.")
        return choices[0].get("message") or {}

    def _select_scope(self, command: str, skills,
                      glasses_available: bool, timeout: float) -> tuple[str, str]:
        index = [{
            "name": skill.identifier,
            "description": getattr(skill, "description", getattr(skill, "visual_description", "")),
            "aliases": list(getattr(skill, "target_aliases", (skill.identifier,))),
            "tools": [tool["name"] for tool in skill.tool_schemas],
        } for skill in skills]
        prompt = (
            "Classify a wearable assistant request before loading skill details. Return only JSON. "
            'Use {"scope":"conversation"} for ordinary conversation or general questions. '
            'Use {"scope":"glasses_view"} only for general scene questions that do '
            'not ask about a robot. Use {"scope":"robot_view"} for any request about '
            'an unnamed robot in the glasses view, including its identity, status, '
            'capabilities, or an action; keep all visual robot candidates available. '
            'Use {"scope":"skill","skill":"name"} when one registered skill is needed. '
            'For conversation, include a short reply as {"scope":"conversation","answer":"..."}. '
            "If the user corrects an earlier visual identification, acknowledge their label "
            "as the observed robot; do not dispute it from a generic appearance. "
            "Choose only a name from the registry. Never perform an action.\n"
            f"Registry: {json.dumps(index, ensure_ascii=False)}\n"
            f"Glasses camera available: {glasses_available}"
        )
        scope_payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": prompt},
                         {"role": "user", "content": command}],
            "stream": False, "max_tokens": 128, "temperature": 0,
        }
        if self.reasoning_effort:
            scope_payload["reasoning_effort"] = self.reasoning_effort
        message = self._complete(scope_payload, timeout, stage="scope")
        selection = self._json_object(message.get("content") or "")
        if selection == {"scope": "conversation"}:
            return "conversation", ""
        if (selection and selection.get("scope") == "conversation"
                and isinstance(selection.get("answer"), str)):
            return "conversation", selection["answer"]
        if selection == {"scope": "glasses_view"} and glasses_available:
            return "glasses_view", ""
        if selection == {"scope": "robot_view"} and (glasses_available or frame is not None):
            return "robot_view", ""
        if (selection and selection.get("scope") == "skill"
                and selection.get("skill") in {skill.identifier for skill in skills}):
            return selection["skill"], ""
        record_event("model_log", {"level": "warning", "stage": "scope",
                                   "message": "Invalid scope selection; using full routing."})
        return "all", ""

    def route(
        self, command: str, skills, *, connected: str | None, frame: bytes | None,
        history: list[dict] | None = None, timeout: float = 30,
        recent_view: str | None = None, glasses_available: bool = True,
        recent_turns: tuple[tuple[str, str], ...] = (),
        frame_wait=None,
    ) -> dict | None:
        all_skills = skills
        named_targets = named_visual_targets(command, all_skills)
        model_frame = self._model_image(frame) if not named_targets else None
        scope = None
        scope_answer = ""
        require_first_tool = False
        if not history and len(skills) > 1:
            scope, scope_answer = self._select_scope(
                command, skills, glasses_available or model_frame is not None, timeout)
            if len(named_targets) == 1 and scope in {"glasses_view", "robot_view"}:
                scope = named_targets[0]
            record_event("model_scope", {"scope": scope, "skill": scope if scope not in {
                "conversation", "glasses_view", "robot_view", "all"} else None})
            if scope == "conversation":
                if scope_answer:
                    return {"answer": scope_answer}
                skills = []
            elif scope in {"glasses_view", "robot_view"}:
                skills = [skill for skill in skills if visual_skill(skill)]
            elif scope != "all":
                skills = [skill for skill in skills if skill.identifier == scope]
                require_first_tool = bool(skills)
            if frame_wait and not named_targets and (scope in {"glasses_view", "robot_view"} or
                               (scope != "conversation" and glasses_available and
                                not named_targets)):
                model_frame = self._model_image(frame_wait())
        elif history and len(skills) > 1:
            previous_calls = [item for item in history if item.get("type") == "function_call"]
            last_call = previous_calls[-1] if previous_calls else None
            if last_call and last_call.get("name") == "identify_device":
                target = last_call.get("arguments", {}).get("target")
                skills = [skill for skill in skills if skill.identifier == target]
            elif last_call:
                owners = {
                    tool["name"]: skill.identifier
                    for skill in skills for tool in skill.tool_schemas
                }
                owner = owners.get(last_call.get("name"))
                if owner:
                    skills = [skill for skill in skills if skill.identifier == owner]
        tools = [schema for skill in skills for schema in skill.tool_schemas]
        visual = [skill.identifier for skill in skills if visual_skill(skill)]
        if skills and visual and not named_targets and (glasses_available or frame is not None):
            tools.append({"type": "function", "name": "identify_device",
                              "description": "Identify one clearly visible registered robot in the current glasses frame. "
                                             "Use unclear if no single robot can be identified.",
                          "parameters": {"type": "object", "properties": {
                              "target": {"type": "string", "enum": [*visual, "unclear"]},
                              "answer": {"type": "string"}}, "required": ["target", "answer"]}})
            if glasses_available:
                tools.append({"type": "function", "name": "request_camera_view",
                              "description": "Read a fresh frame from the user's glasses camera.",
                              "parameters": {"type": "object", "properties": {}}})
        elif not skills and not history and command and glasses_available:
            if scope == "glasses_view":
                tools.append({"type": "function", "name": "request_camera_view",
                              "description": "Read a fresh frame from the user's glasses camera.",
                              "parameters": {"type": "object", "properties": {}}})
        if scope == "robot_view" and model_frame is not None and not history:
            tools = [tool for tool in tools if tool["name"] == "identify_device"]
            require_first_tool = bool(tools)
        streams = ", ".join(resource["name"] for skill in skills
                            for resource in getattr(skill, "stream_resources", ())
                            if resource.get("name"))
        prompt = (f"{SYSTEM_PROMPT}\n\nConnected visual device: {connected or 'none'} "
                  "(connection state is not target selection).\n"
                  f"Robots named in this request: {', '.join(named_targets) or 'none'}. "
                  "Use a named robot's tools for its robot requests.\n"
                  f"Most recent camera viewpoint: {recent_view or 'none'}. "
                  "This identifies the source of the previous view, not a current image.\n"
                  f"Glasses camera available: {glasses_available}.\n"
                  f"Published stream names: {streams or 'none'}.\n"
                  f"Registered skills:\n{skill_catalog(skills)}")
        if not history:
            content = [{"type": "text", "text": command}]
            if model_frame is not None:
                if visual and not named_targets:
                    content.append({"type": "text", "text": "Current glasses frame to identify:"})
                content.append({"type": "image", "data": base64.b64encode(model_frame).decode(),
                                "mime_type": "image/jpeg"})
                if visual and not named_targets:
                    content.extend(reference_parts(skills))
            history = [*previous_turn_steps(recent_turns),
                       {"type": "user_input", "content": content}]
        messages: list[dict] = [{"role": "system", "content": prompt}]
        for item in history:
            kind = item.get("type")
            if kind == "user_input":
                parts = self._parts(item["content"])
                content = (" ".join(part["text"] for part in parts)
                           if all(part["type"] == "text" for part in parts) else parts)
                messages.append({"role": "user", "content": content})
            elif kind == "model_output":
                messages.append({"role": "assistant", "content": self._compact_text(" ".join(
                    part["text"] for part in item.get("content", []) if part.get("type") == "text"), 2000)})
            elif kind == "function_call":
                tool_call = {
                    "id": item["id"], "type": "function", "function": {
                        "name": item["name"], "arguments": json.dumps(item["arguments"]),
                    }}
                if messages[-1].get("role") == "assistant":
                    messages[-1].setdefault("tool_calls", []).append(tool_call)
                else:
                    messages.append({"role": "assistant", "content": None,
                                     "tool_calls": [tool_call]})
            elif kind == "function_result":
                parts = self._parts(item["result"])
                text_parts = [part["text"] for part in parts if part["type"] == "text"]
                images = [part for part in parts if part["type"] == "image_url"]
                messages.append({"role": "tool", "tool_call_id": item["call_id"],
                                 "content": self._compact_text(" ".join(text_parts))})
                if images:
                    messages.append({"role": "user", "content": [
                        {"type": "text", "text": "Fresh tool camera view:"}, *images]})
        payload = {"model": self.model, "messages": messages, "stream": False,
                   "max_tokens": self.max_tokens}
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        if tools:
            payload["tools"] = [{"type": "function", "function": {
                "name": tool["name"], "description": tool["description"],
                "parameters": tool["parameters"]}} for tool in tools]
            if require_first_tool:
                payload["tool_choice"] = "required"
        message = self._complete(payload, timeout)
        progress = message.get("content") or ""
        if isinstance(progress, list):
            progress = " ".join(part.get("text", "") for part in progress
                                if isinstance(part, dict))
        progress = progress.strip() if isinstance(progress, str) else ""
        calls = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except ValueError as error:
                raise GeminiError("Qwen returned invalid tool arguments.") from error
            if not call.get("id") or not isinstance(arguments, dict):
                raise GeminiError("Qwen returned an invalid tool call.")
            calls.append({"type": "function_call", "id": call["id"],
                          "name": function.get("name"), "arguments": arguments})
        if calls:
            commentary = ([{"type": "model_output", "content": [{"type": "text", "text": progress}]}]
                          if progress else [])
            continuation = [*history, *commentary, *calls]
            if len(calls) == 1:
                return {**calls[0], "history": continuation, "progress": progress}
            return {"calls": calls, "history": continuation, "progress": progress}
        return {"answer": progress} if progress else None

class VoiceAgent:
    def __init__(
        self, router: GeminiRouter, skills, *, feedback: bool = True,
        frame_capture=capture_frame,
    ):
        self.router = router
        self.flow = ExecutionFlow()
        self.skills = list(skills) if isinstance(skills, (list, tuple)) else [skills]
        self.tools = index_tools(self.skills)
        for registered in self.skills:
            bind = getattr(registered, "bind_skills", None)
            if bind is not None:
                bind(self.skills)
        self.skill = self.skills[0] if len(self.skills) == 1 else None
        self.active_visual_device: str | None = None
        self.recent_view: str | None = None
        self.recent_view_at = 0.0
        self.frame_capture = frame_capture
        self.feedback = feedback
        self.feedback_queue: queue.Queue[tuple[str, str]] = queue.Queue(maxsize=8)
        if feedback:
            threading.Thread(target=self._deliver_feedback, daemon=True).start()
        self.session_id: str | None = None
        self.wake_until = 0.0
        self.wake_prefix_until = 0.0
        self.last_command = ""
        self.last_at = 0.0
        self.recent_turns: deque[tuple[str, str]] = deque(maxlen=3)
        self._run_lock = threading.Lock()
        self._active_cancel: threading.Event | None = None
        self._command_epoch = 0
        self._stop_pending = False
        self._trace_run_id: str | None = None
        self._warming = False
        self._warmed_session: str | None = None
        if feedback and hasattr(router, "warm_up"):
            threading.Thread(target=self._watch_glasses, daemon=True, name="glasses-watch").start()

    def _watch_glasses(self) -> None:
        """Warm the model as soon as glasses connect, without waiting for the first command."""
        while True:
            try:
                sessions = get_json(f"{relay_url()}/control/sessions").get("sessions", [])
                if len(sessions) == 1:
                    self._warm_router(sessions[0])
            except (URLError, TimeoutError, ValueError):
                pass
            time.sleep(3)

    def _refresh_session(self) -> None:
        try:
            sessions = get_json(f"{relay_url()}/control/sessions").get("sessions", [])
        except (URLError, TimeoutError, ValueError):
            sessions = []
        current = sessions[0] if len(sessions) == 1 else None
        if current != self.session_id:
            self.session_id = current
            self.active_visual_device = None
            self.recent_view = None
            self.recent_turns.clear()
            if current:
                print(f"Glasses session connected: {current}", flush=True)
                self._warm_router(current)

    def _warm_router(self, session_id: str) -> None:
        """Send the full system prompt once per glasses session so the first real command is fast."""
        warm_up = getattr(self.router, "warm_up", None)
        if warm_up is None or self._warming or self._warmed_session == session_id:
            return
        self._warming = True
        self._warmed_session = session_id

        def run() -> None:
            started = time.monotonic()
            print("Warming up the model for this glasses session...", flush=True)
            try:
                warm_up(self.skills)
                print(f"Model warm in {time.monotonic() - started:.1f}s", flush=True)
            finally:
                self._warming = False

        threading.Thread(target=run, daemon=True, name="router-warm-up").start()

    def _speak(self, message: str, *, audio: bool = True) -> None:
        print(console_safe(f"AGENT: {message}"), flush=True)
        if not audio or not self.feedback or not self.session_id:
            return
        try:
            self.feedback_queue.put_nowait((self.session_id, spoken_reply(message)))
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
            f"{relay_url()}/control/{session_id}/speak",
            data=json.dumps({"text": message}).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=50) as response:
                result = json.load(response)
            print(f"Glasses feedback: {result.get('status', 'unknown')}", flush=True)
            record_event("agent_log", {"level": "info", "stage": "feedback",
                                       "status": result.get("status", "unknown")})
        except (HTTPError, URLError, TimeoutError, ValueError) as error:
            print(f"Glasses feedback failed: {error}", flush=True)
            record_event("agent_error", {"stage": "feedback", "message": str(error)})

    def _execute(
        self, skill, name: str, arguments: dict, cancel: threading.Event,
        call_id: str | None = None,
    ) -> str | ToolImageResult | ToolFramesResult:
        self.skill = skill
        trace = {"run_id": self._trace_run_id, "call_id": call_id, "skill": skill.identifier,
                 "tool": name, "arguments": trace_value(arguments)}
        record_event("tool_call", trace)
        started = time.monotonic()
        result = None
        failure = None
        try:
            if cancel.is_set():
                return ToolFailure("Workflow stopped.")
            execute_step = getattr(skill, "execute_step", None)
            if execute_step:
                result = execute_step(name, arguments, cancel)
            else:
                result = skill.execute(name, arguments)
            if isinstance(result, (ToolImageResult, ToolFramesResult)) and not getattr(
                skill, "historical_images", False
            ):
                self.recent_view = skill.identifier
                self.recent_view_at = time.monotonic()
            return result
        except Exception as error:
            failure = {"type": type(error).__name__, "message": str(error)}
            raise
        finally:
            record_event("tool_finished", {
                **trace, "result": trace_value(result), "error": trace_value(failure),
                "status": "error" if failure else "failed" if isinstance(result, ToolFailure) else "ok",
                "duration_ms": round((time.monotonic() - started) * 1000),
            })

    def _camera_frame(self) -> bytes:
        try:
            return self.frame_capture(self.session_id or "")
        except (OSError, RuntimeError) as error:
            raise CameraUnavailable(str(error)) from error

    def _connected_device(self) -> str | None:
        if self.active_visual_device and any(
            skill.identifier == self.active_visual_device and skill.connected for skill in self.skills
        ):
            return self.active_visual_device
        return next((skill.identifier for skill in self.skills
                     if visual_skill(skill) and skill.connected), None)

    def _dispatch(
        self, command: str, command_text: str, cancel: threading.Event, *, from_glasses: bool,
        frame: bytes | None = None,
        frame_wait=None,
    ) -> str:
        for skill in self.skills:
            begin_workflow = getattr(skill, "begin_workflow", None)
            if begin_workflow is not None:
                begin_workflow()
        recent_turns = tuple(self.recent_turns)
        identified_target: dict[str, str | None] = {"name": None}
        selected_frame: bytes | None = None
        progress_count = 0
        def await_frame():
            nonlocal selected_frame
            selected_frame = frame_wait() if frame_wait is not None else None
            return selected_frame
        def emit(kind: str, data: dict) -> None:
            nonlocal progress_count
            if kind == "workflow_started":
                self._trace_run_id = data["run_id"]
            record_event(kind, trace_value({**data, "run_id": data.get("run_id", self._trace_run_id)}))
            if (kind == "workflow_progress" and from_glasses and not cancel.is_set()
                    and progress_count < 3):
                progress = limit_agent_words(clean_agent_text(data["text"]), maximum=24)
                if progress:
                    progress_count += 1
                    self._speak(progress)

        def decide(view, history, timeout):
            route_options = {"frame_wait": await_frame} if (
                isinstance(self.router, QwenRouter) and not history and frame_wait is not None
                and not named_visual_targets(command_text, self.skills)
            ) else {}
            decision = self.router.route(
                command_text, self.skills, connected=self._connected_device(), frame=view,
                history=history, timeout=timeout,
                recent_view=(self.recent_view if self.recent_view is not None
                             and time.monotonic() - self.recent_view_at < RECENT_VIEW_SECONDS else None),
                glasses_available=from_glasses and self.session_id is not None,
                recent_turns=recent_turns,
                **route_options,
            )
            if decision and decision.get("answer") and not decision.get("calls"):
                for skill in self.skills:
                    check = getattr(skill, "supports_reply", None)
                    if check and not check(decision["answer"]):
                        return {"unverified_action": True}
            return decision

        return self.flow.run(
            cancel=cancel, frame=frame, emit=emit,
            completion_required=lambda: any(
                getattr(skill, "needs_visual_completion", False) for skill in self.skills
            ),
            decide=decide,
            execute=lambda decision, view: self._apply_decision(
                decision, view or selected_frame, command_text, cancel, from_glasses=from_glasses,
                identified_target=identified_target,
            ),
        )

    def _apply_decision(
        self, decision: dict, frame: bytes | None, command_text: str, cancel: threading.Event,
        *, from_glasses: bool, identified_target: dict[str, str | None] | None = None,
    ) -> tuple[str, bytes | tuple[tuple[str, bytes], ...] | None]:
        if from_glasses and self.feedback:
            session_id = self.session_id
            self._refresh_session()
            if self.session_id != session_id:
                record_event("agent_error", {"stage": "session", "message": "Glasses session changed during routing."})
                return ToolFailure("The glasses session changed. Please repeat the command."), None
        if cancel.is_set():
            return ToolFailure("Workflow stopped."), None

        name = decision["name"]
        arguments = decision.get("arguments")
        if not isinstance(arguments, dict):
            return ToolFailure("Gemini returned invalid tool arguments. Please try again."), None
        if name in {"request_camera_view", "identify_device"} and named_visual_targets(
            command_text, self.skills
        ):
            return ToolFailure("Use the robot named in the request without identifying it from the glasses."), None
        if name == "request_camera_view" and not arguments:
            try:
                image = self._camera_frame()
                self.recent_view = "glasses"
                self.recent_view_at = time.monotonic()
                return "Fresh glasses camera frame.", image
            except CameraUnavailable:
                return ToolFailure(
                    "I couldn't get a fresh camera view. Say the robot's name or "
                    "look at it while speaking."
                ), None
        if name == "identify_device" and frame:
            if arguments.get("target") == "unclear":
                return "I couldn't identify one robot in this frame. Which robot do you mean?", None
            named_targets = named_visual_targets(command_text, self.skills)
            if (len(named_targets) == 1
                    and arguments.get("target") != named_targets[0]):
                return (
                    f"The request names {named_targets[0]}. Identify that robot, "
                    "or answer from its skill.",
                    None,
                )
            skill = next((skill for skill in self.skills if skill.identifier == arguments.get("target")
                          and visual_skill(skill)), None)
            answer = arguments.get("answer")
            if skill and isinstance(answer, str):
                if skill.connected:
                    self.active_visual_device = skill.identifier
                if identified_target is not None:
                    identified_target["name"] = skill.identifier
                return answer[:160], None
        if not isinstance(name, str) or name not in self.tools:
            return ToolFailure("That action is unavailable. Please try again."), None
        skill, schema = self.tools[name]
        named_targets = named_visual_targets(command_text, self.skills)
        if (len(named_targets) == 1 and visual_skill(skill)
                and skill.identifier != named_targets[0]):
            return (
                f"The request names {named_targets[0]}, but {name} belongs to "
                f"{skill.identifier}. Select a tool for {named_targets[0]} or answer "
                "from that robot's skill.",
                None,
            )
        if visual_skill(skill) and not named_targets and (
            identified_target is None or identified_target["name"] != skill.identifier
        ):
            if frame is None:
                return ToolFailure(
                    "Which robot do you mean? Say its name or look at it while speaking."
                ), None
            return (
                "Identify the robot in the current glasses frame with identify_device "
                "before calling a robot tool. If it is unclear, ask the user which robot.",
                None,
            )
        parameters = schema.get("parameters", {})
        normalize = getattr(skill, "normalize_arguments", None)
        if normalize:
            arguments = normalize(name, arguments)
        properties = parameters.get("properties", {})
        if (set(arguments) - properties.keys()
                or set(parameters.get("required", ())) - arguments.keys()):
            return ToolFailure("Gemini returned invalid tool arguments. Please try again."), None
        if any("enum" in properties[key] and value not in properties[key]["enum"]
               for key, value in arguments.items()):
            return ToolFailure("That action is unavailable."), None
        if not Draft202012Validator(parameters).is_valid(arguments):
            return ToolFailure("Gemini returned invalid tool arguments. Please try again."), None
        if name in getattr(skill, "vision_tools", ()) and not (skill.connected or frame):
            return ToolFailure("Connect to the device first, or point the glasses at it."), None
        check = getattr(skill, "validate_request", None)
        if check and (message := check(name, arguments, command_text)):
            return ToolFailure(message), None
        result = self._execute(skill, name, arguments, cancel, decision.get("id"))
        if isinstance(result, ToolImageResult):
            return result.text, result.jpeg
        if isinstance(result, ToolFramesResult):
            return result.text, result.frames
        return result, None

    def command_from_transcript(self, transcript: str) -> str | None:
        """Apply the wake gate as final transcripts arrive, before queueing commands."""
        transcript = transcript.strip()
        if not transcript:
            return None
        wake_match = WAKE.match(transcript)
        if wake_match:
            command_text = transcript[wake_match.end() :].strip()
            self.wake_until = time.monotonic() + 3
            if not command_text:
                return None
        elif WAKE_START.fullmatch(transcript.strip()):
            self.wake_prefix_until = time.monotonic() + 3
            return None
        elif time.monotonic() < self.wake_prefix_until and (
            glasses_match := GLASSES_PREFIX.match(transcript.strip())
        ):
            command_text = transcript[glasses_match.end() :].strip()
            self.wake_until = time.monotonic() + 3
            if not command_text:
                return None
        elif time.monotonic() < self.wake_until:
            command_text = transcript
        else:
            return None
        self.wake_until = 0.0
        self.wake_prefix_until = 0.0
        return command_text

    @property
    def command_epoch(self) -> int:
        with self._run_lock:
            return self._command_epoch

    def request_stop(self, *, background: bool = False, audio: bool = True) -> str | None:
        """Cancel the run and invalidate queued commands before contacting hardware."""
        with self._run_lock:
            self._command_epoch += 1
            running = self._active_cancel is not None
            if self._active_cancel is not None:
                self._active_cancel.set()
            if self._stop_pending:
                return None
            self._stop_pending = True
        record_event("workflow_stop_requested", {})

        def stop() -> str:
            try:
                results = []
                for skill in self.skills:
                    emergency_stop = getattr(skill, "emergency_stop", None)
                    if not emergency_stop or not skill.connected:
                        continue
                    try:
                        results.append(emergency_stop())
                    except Exception as error:
                        record_event("agent_error", {
                            "stage": "stop", "skill": skill.identifier, "error": type(error).__name__,
                        })
                        results.append(f"I couldn't confirm the stop for {skill.identifier}.")
                reply = " ".join(results) if results else (
                    "Workflow stopped." if running else "No robot is connected."
                )
                reply = limit_agent_words(clean_agent_text(reply))
                self.recent_turns.append(("stop", reply))
                self._speak(reply, audio=audio)
                record_event("response", {"text": reply})
                return reply
            finally:
                with self._run_lock:
                    self._stop_pending = False

        if background:
            threading.Thread(target=stop, daemon=True, name="voice-priority-stop").start()
            return None
        return stop()

    def handle_transcript(self, transcript: str) -> str | None:
        command_text = self.command_from_transcript(transcript)
        if command_text is None:
            return None
        if normalize(command_text) in STOP_COMMANDS:
            return self.request_stop()
        return self.handle_command(command_text, epoch=self.command_epoch)

    def handle_text(self, text: str) -> str | None:
        """Run typed input through the same workflow without a wake word or audio session."""
        command_text = WAKE.sub("", text.strip(), count=1)
        command = normalize(command_text)
        if not command:
            raise ValueError("Enter a command for the agent.")
        if command in STOP_COMMANDS:
            record_event("command", {"text": command, "source": "text"})
            return self.request_stop(audio=False)
        return self.handle_command(command_text, epoch=self.command_epoch, source="text")

    def handle_command(
        self, command_text: str, *, epoch: int,
        source: Literal["voice", "phone", "text"] = "voice",
        frame: bytes | None = None,
        frame_wait=None,
    ) -> str | None:
        command = normalize(command_text)
        if not command:
            return None
        self._refresh_session()
        from_glasses = source in {"voice", "phone"}
        if source == "voice" and not self.session_id and self.feedback:
            record_event("agent_error", {"stage": "session", "message": "No unique glasses control session."})
            return None
        now = time.monotonic()
        if command == self.last_command and now - self.last_at < 2:
            return None
        cancel = threading.Event()
        with self._run_lock:
            if epoch != self._command_epoch or self._stop_pending or self._active_cancel is not None:
                return None
            self._active_cancel = cancel
            self.last_command, self.last_at = command, now
        print(console_safe(f"COMMAND: {command}"), flush=True)
        record_event("command", {"text": command, "source": source})
        self._trace_run_id = None
        started = time.monotonic()
        try:
            message = self._dispatch(command, command_text, cancel, from_glasses=from_glasses,
                                     frame=frame, frame_wait=frame_wait)
        except GeminiError as error:
            message = str(error)
            record_event("agent_error", {"stage": "gemini", "message": message})
        except CameraUnavailable as error:
            message = "I need a live camera view to identify the robot."
            record_event("agent_error", {"stage": "camera", "message": str(error)})
        except Exception as error:
            print(f"Agent command error: {type(error).__name__}", flush=True)
            record_event("agent_error", {"stage": "dispatch", "error": type(error).__name__})
            message = "I could not process that command. Check the agent activity log."
        finally:
            with self._run_lock:
                self._active_cancel = None
        if cancel.is_set():
            message = "Workflow stopped."
        else:
            message = limit_agent_words(clean_agent_text(message))
            self._speak(message, audio=from_glasses)
        self.recent_turns.append((command_text, message))
        record_event("response", {
            "run_id": self._trace_run_id, "text": message, "source": source,
            "duration_ms": round((time.monotonic() - started) * 1000),
        })
        self._trace_run_id = None
        return message


def listen_rtsp(agent: VoiceAgent) -> None:
    settings = load_local_env()
    voice_input = settings.get("VOICE_INPUT", "audio").strip().lower()
    if voice_input not in {"audio", "meta_dat"}:
        raise ValueError("VOICE_INPUT must be audio or meta_dat")
    if voice_input == "meta_dat":
        # The phone has already recognized and wake-gated these utterances. Running
        # a second recognizer on the media stream could execute the same command twice.
        agent.speech_backend = "meta_dat"
        agent.speech_model = "Meta DAT"
        print("Speech: Meta DAT phone transcripts; media audio remains available.", flush=True)
        threading.Event().wait()
        return
    from speech import WakeWhisper
    try:
        transcriber = agent.router if hasattr(agent.router, "transcribe") else None
        speech = WakeWhisper(settings, record_event, transcriber=transcriber)
    except Exception as error:
        raise RuntimeError(
            "Speech input could not load. Check the wake model and selected transcriber "
            "as described in voice_agent/README.md. "
            f"Cause: {type(error).__name__}"
        ) from error
    print(f"Speech: local keyword spotting + {speech.model_name}", flush=True)
    agent.speech_backend = "wake_minicpm" if transcriber else "wake_whisper"
    agent.speech_model = speech.model_name
    try:
        _listen_audio(agent, speech=speech)
    finally:
        speech.close()


def _listen_audio(agent, *, speech):
    utterances: queue.Queue[tuple[str, float, int]] = queue.Queue(maxsize=4)
    last_wait_notice = 0.0

    def submit_transcript(text: str) -> None:
        print(f"TRANSCRIPT: {text}", flush=True)
        record_event("transcript", {"text": text, "final": True})
        if agent is None:
            return
        command = agent.command_from_transcript(text)
        if command is None:
            return
        if normalize(command) in STOP_COMMANDS:
            agent.request_stop(background=True)
            return
        try:
            utterances.put_nowait((command, time.monotonic(), agent.command_epoch))
        except queue.Full:
            record_event("agent_error", {"stage": "audio", "message": "Command queue full."})

    def dispatch_commands() -> None:
        while True:
            command, queued_at, epoch = utterances.get()
            try:
                if time.monotonic() - queued_at > 8:
                    record_event("agent_error", {"stage": "audio", "message": "Expired queued utterance."})
                    continue
                agent.handle_command(command, epoch=epoch)
            except Exception as error:  # noqa: BLE001 keep capture alive after tool failures
                print(f"Agent worker failed: {error}", file=sys.stderr, flush=True)
            finally:
                utterances.task_done()

    threading.Thread(target=dispatch_commands, daemon=True).start()
    while True:
        command = [
            os.environ.get("FFMPEG_PATH", "ffmpeg"),
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
            "-timeout",
            "5000000",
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
        speech.reset()
        audio_started = False
        try:
            assert process.stdout is not None
            while process.poll() is None:
                # select() on Windows supports sockets, not subprocess pipes.
                # A blocking pipe read also avoids polling/buffering audio.
                audio = os.read(process.stdout.fileno(), 4000)
                if not audio:
                    break
                if not audio_started:
                    audio_started = True
                    print("Receiving glasses audio.", flush=True)
                    record_event("agent_status", {"audio": "receiving"})
                for text in speech.feed(audio):
                    submit_transcript(text)
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait()
            if audio_started:
                record_event("agent_status", {"audio": "disconnected"})
        time.sleep(2)
