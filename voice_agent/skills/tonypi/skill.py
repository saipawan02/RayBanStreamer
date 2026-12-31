"""TonyPi skill backed by the live balance service at port 8085."""

from __future__ import annotations

import json
import re
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from workflow import ToolFailure

from .tools import TonyPiTools


PHRASES = (
    "tonypi", "tony pi", "tony pie", "walk", "move forward", "move backward",
    "turn left", "turn right", "wave", "bow", "look around", "look left",
    "look right", "look up", "look down", "camera", "robot status",
)

TOOLS = [
    {"type": "function", "name": "skill_guide", "description": "Read TonyPi’s balance guide.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "balance_status",
     "description": "Read TonyPi's balance state, phase, tilt, current job, and recent events.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "balanced_move",
     "description": "Move TonyPi through the balance service. Check balance_status first and wait for completion.",
     "parameters": {"type": "object", "properties": {
         "direction": {"type": "string", "enum": ["forward", "backward", "turn_left", "turn_right"]},
         "steps": {"type": "integer", "minimum": 1, "maximum": 40, "default": 2},
         "wait": {"type": "boolean", "default": True},
     }, "required": ["direction"], "additionalProperties": False}},
    {"type": "function", "name": "stop_balanced_move",
     "description": "Stop the current balance movement and clear queued movements.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "list_actions",
     "description": "List the gestures currently offered by this TonyPi.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "do_action",
     "description": "Play one gesture from list_actions, such as wave or bow. Wait by default.",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string"},
         "slow": {"type": "number", "minimum": 1, "maximum": 3, "default": 1},
         "wait": {"type": "boolean", "default": True},
     }, "required": ["name"], "additionalProperties": False}},
    {"type": "function", "name": "look_around",
     "description": "Sweep TonyPi's head, capture views at each stop, and return the views.",
     "parameters": {"type": "object", "properties": {
         "tilt": {"type": "integer", "minimum": 1000, "maximum": 2000, "default": 1500},
         "span": {"type": "integer", "minimum": 100, "maximum": 700, "default": 600},
         "stops": {"type": "integer", "minimum": 2, "maximum": 9, "default": 5},
     }, "additionalProperties": False}},
    {"type": "function", "name": "camera_snapshot",
     "description": "Capture one fresh image from TonyPi's head camera.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "move_head",
     "description": "Move TonyPi's head to absolute pan and tilt PWM values.",
     "parameters": {"type": "object", "properties": {
         "pan": {"type": "integer", "minimum": 800, "maximum": 2200},
         "tilt": {"type": "integer", "minimum": 1000, "maximum": 2000},
     }, "required": ["pan", "tilt"], "additionalProperties": False}},
    {"type": "function", "name": "center_head",
     "description": "Center TonyPi's head.",
     "parameters": {"type": "object", "properties": {}}},
]


class TonyPiSkill:
    identifier = "tonypi"
    visually_identifiable = True
    visual_reference = "tonypi"
    target_aliases = ("tonypi", "tony pi", "tony pie")
    description = (
        "TonyPi humanoid robot with balance, walking, gestures, head controls and camera."
    )
    visual_description = (
        "Reference image: an upright white and black humanoid with a small rounded "
        "camera head, two jointed arms, two long segmented legs with dark joints, "
        "a white boxy torso, and broad white feet. The bipedal human shape distinguishes it "
        "from the low four-legged RoSPug and the rounded tabletop Reachy Mini."
    )

    def __init__(self, base_url: str, *, dry_run: bool = False):
        self.begin_workflow()
        if "://" not in base_url:
            base_url = f"http://{base_url}:8085"
        self.tools = TonyPiTools(base_url, dry_run=dry_run)
        self.phrases = PHRASES
        self.operations = {t["name"]: t for t in self.tools.catalog(TOOLS)}
        self.tool_schemas = [{
            "type": "function", "name": "tonypi_call_tool",
            "description": "Run one TonyPi operation with automatic readiness and follow-up "
                           "status checks. Use balance_status only for explicit status questions.",
            "parameters": {"type": "object", "properties": {
                "tool_name": {"type": "string", "enum": list(self.operations)},
                "arguments": {"type": "object", "description": "Exact operation arguments from the TonyPi guide."},
            }, "required": ["tool_name", "arguments"], "additionalProperties": False},
        }]
        self.camera_url = f"http://{urlsplit(base_url).hostname}:8081/stream"
        self.stream_resources = [{
            "name": "TonyPi camera",
            "aliases": self.target_aliases,
            "url": self.camera_url,
        }]

    @property
    def instructions(self) -> str:
        path = Path(__file__).with_name("skills.md")
        schemas = {name: op["parameters"] for name, op in self.operations.items()}
        return (self.tools.guide + "\n" + path.read_text(encoding="utf-8")
                + "\nOperation argument schemas: " + json.dumps(schemas))

    @property
    def connected(self) -> bool:
        return self.tools.connected

    @property
    def context(self) -> str:
        return "TonyPi balance service running" if self.connected else "TonyPi balance service unavailable"

    def reset(self) -> None:
        self.tools.connected = False
        self.begin_workflow()

    def begin_workflow(self) -> None:
        self.action_results: list[dict] = []

    def supports_reply(self, answer: str) -> bool:
        """Check assertions in model output only. Never infer a tool from speech."""
        if not re.search(
            r"\b(?:tony\s*pi(?:e)?|robot|he|it|i)\s+(?:(?:is|has|just|now|successfully)\s+)*"
            r"(?:wav(?:ed|es|ing)|bow(?:ed|s|ing))\b", answer, re.I,
        ):
            return True
        for gesture, stem in (("wave", "wav"), ("bow", "bow")):
            if re.search(rf"\b{stem}(?:ed|es|s|ing)\b", answer, re.I) and not any(
                entry["tool"] == "do_action" and entry["arguments"].get("name") == gesture
                and not entry["simulated"] for entry in self.action_results
            ):
                return False
        return True

    def start(self) -> str:
        return self.execute("balance_status", {})

    def emergency_stop(self) -> str:
        return self.execute("stop_balanced_move", {})

    def execute(self, name: str, arguments: dict):
        return self.execute_step(name, arguments, Event())

    def execute_step(self, name: str, arguments: dict, cancel: Event):
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if name == "tonypi_call_tool":
            if not Draft202012Validator(self.tool_schemas[0]["parameters"]).is_valid(arguments):
                return ToolFailure("Invalid TonyPi operation.")
            name, arguments = arguments["tool_name"], arguments["arguments"]
        schema = self.operations.get(name)
        if not schema or not Draft202012Validator(schema["parameters"]).is_valid(arguments):
            return ToolFailure("Unknown TonyPi tool or invalid arguments.")
        result = self.tools.call(name, arguments, cancel)
        if (name in {"do_action", "balanced_move", "move_head", "center_head",
                     "look_around", "stop_balanced_move"}
                and not isinstance(result, ToolFailure) and not cancel.is_set()):
            self.action_results.append({
                "tool": name, "arguments": arguments,
                "result": getattr(result, "text", result),
                "simulated": self.tools.dry_run,
            })
        return result


def create_skill(settings: dict[str, str], *, dry_run: bool) -> TonyPiSkill:
    base_url = settings.get("TONYPI_URL", "")
    if not base_url:
        host = settings.get("TONYPI_HOST", "192.168.1.7")
        base_url = f"http://{host}:8085"
    return TonyPiSkill(base_url, dry_run=dry_run)
