"""Reachy Mini persona app control via its live skill guide and MCP endpoint."""

from __future__ import annotations

import time
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit

from workflow import ToolFailure

from .tools import ReachyMiniTools


TOOL_SCHEMAS = [
    {"type": "function", "name": "reachy_mini_status",
     "description": "Read Reachy Mini robot, persona, LLM and media status from /status.",
     "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"type": "function", "name": "reachy_mini_read_skill",
     "description": "Read Reachy Mini's current instructions from /skill.md.",
     "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"type": "function", "name": "reachy_mini_list_tools",
     "description": "Discover Reachy Mini MCP tools and their live argument schemas.",
     "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"type": "function", "name": "reachy_mini_call_tool",
     "description": "Call one Reachy Mini MCP control tool. The adapter validates arguments "
                    "and checks status before and after changes. Use the separate status "
                    "tool for explicit status questions.",
     "parameters": {"type": "object", "properties": {
         "tool_name": {"type": "string"},
         "arguments": {"type": "object", "description": "Arguments from the live MCP schema."},
     }, "required": ["tool_name", "arguments"], "additionalProperties": False}},
]


class ReachyMiniSkill:
    identifier = "reachy-mini"
    description = (
        "Reachy Mini persona app: robot connection, wake and sleep, camera, "
        "microphone, speaker, volume, and readiness."
    )
    visual_description = (
        "Reference image: a white tabletop robot with a smooth rounded body and a "
        "wide rounded rectangular head. Two large black circular eyes sit in a "
        "dark horizontal face panel. It has short side joints rather than long "
        "walking legs. The paired black eyes and rounded white body are the "
        "strongest cues."
    )
    visually_identifiable = True
    visual_reference = "reachy_mini"
    target_aliases = (
        "reachy mini", "reachy-mini", "reachy", "richie", "richie mini",
        "richie minnie", "richimini",
    )
    phrases = target_aliases
    tool_schemas = TOOL_SCHEMAS

    def __init__(self, base_url: str, *, token: str = "", dry_run: bool = False):
        parsed = urlsplit(base_url)
        if (parsed.scheme not in {"http", "https"} or not parsed.netloc
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("REACHY_MINI_URL must be an HTTP origin")
        self.tools = ReachyMiniTools(base_url, token=token, dry_run=dry_run)
        self._instructions_cache = ""
        self._instructions_checked_at = 0.0

    @property
    def instructions(self) -> str:
        expired = time.monotonic() - self._instructions_checked_at > 60
        if not self._instructions_checked_at or expired:
            remote = self.tools.read_skill()
            self._instructions_checked_at = time.monotonic()
            if not isinstance(remote, ToolFailure):
                self._instructions_cache = remote
        local = Path(__file__).with_name("skills.md").read_text(encoding="utf-8")
        fallback = "Live guide unavailable. Read reachy_mini_read_skill before an action."
        return local + "\n" + (self._instructions_cache or fallback)

    @property
    def connected(self) -> bool:
        return self.tools.robot_connected

    @property
    def context(self) -> str:
        state = "robot linked" if self.connected else "robot link unconfirmed"
        return f"Reachy Mini configured at {self.tools.base_url}; {state}"

    def start(self) -> str:
        return self.tools.status(Event())

    def reset(self) -> None:
        self.tools.reset()
        self._instructions_cache = ""
        self._instructions_checked_at = 0.0

    def execute(self, name: str, arguments: dict):
        return self.execute_step(name, arguments, Event())

    def normalize_arguments(self, name: str, arguments: dict) -> dict:
        # Qwen sometimes fills empty read-only schemas with wrapper arguments.
        # These tools have no parameters, so discard those invented fields.
        if name in {"reachy_mini_status", "reachy_mini_read_skill",
                    "reachy_mini_list_tools"}:
            return {}
        return arguments

    def execute_step(self, name: str, arguments: dict, cancel: Event):
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if not isinstance(arguments, dict):
            return ToolFailure("Invalid Reachy Mini arguments.")
        if name == "reachy_mini_call_tool" and set(arguments) == {"tool_name", "arguments"}:
            tool_name, payload = arguments["tool_name"], arguments["arguments"]
            if isinstance(tool_name, str) and isinstance(payload, dict):
                return self.tools.call_tool(tool_name, payload, cancel)
        elif not arguments:
            if name == "reachy_mini_status":
                return self.tools.status(cancel)
            if name == "reachy_mini_read_skill":
                return self.tools.read_skill()
            if name == "reachy_mini_list_tools":
                return self.tools.list_tools()
        return ToolFailure("That Reachy Mini command is unavailable.")


def create_skill(settings: dict[str, str], *, dry_run: bool) -> ReachyMiniSkill:
    return ReachyMiniSkill(settings.get("REACHY_MINI_URL", "http://192.168.1.2:8091"),
                           token=settings.get("REACHY_MINI_TOKEN", ""), dry_run=dry_run)
