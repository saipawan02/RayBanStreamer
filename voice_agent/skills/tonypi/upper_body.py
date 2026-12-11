"""TonyPi head, arm, and gripper controls backed by MCP."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from threading import Event

from mcp import StdioServerParameters
from mcp.types import TextContent

from skills.mcp_client import LocalMCPClient, MCPUnavailable
from workflow import ToolFailure

from .actuators import JOINT_IDS, POSE_KEYS
from .motion import TOOL_NAME, TOOL_SCHEMA, compile_plan

logger = logging.getLogger(__name__)

def _tool(name: str, description: str, **choices: list[str]) -> dict:
    return {
        "type": "function", "name": name, "description": description,
        "parameters": {
            "type": "object",
            "properties": {
                key: {"type": "string", "enum": values} for key, values in choices.items()
            },
            "required": list(choices),
        },
    }


TOOL_SCHEMAS = [
    TOOL_SCHEMA,
    {
        "type": "function",
        "name": "tonypi_set_head",
        "description": "Set TonyPi's head pan and tilt to absolute values through POST /head. "
                       "Use for look left, right, up, down, center, or exact positions. "
                       "Center is 1500/1500; right uses pan below 1500, left above; "
                       "up uses tilt above 1500, down below. Both values are required.",
        "parameters": {
            "type": "object",
            "properties": {
                "pan": {"type": "integer", "minimum": 1000, "maximum": 2000},
                "tilt": {"type": "integer", "minimum": 1000, "maximum": 2000},
            },
            "required": ["pan", "tilt"],
            "additionalProperties": False,
        },
    },
    _tool("tonypi_set_gripper", "Open or close one TonyPi gripper.", hand=["left", "right"],
          state=["open", "close"]),
    {
        "type": "function",
        "name": "tonypi_move_arms",
        "description": (
            "Move one or both arms using calibrated positions, a fraction between two "
            "calibrated positions, or an explicitly requested pulse. Select each motor "
            "by joint name or its arm bus servo ID. "
            "Use shoulder_fwd for forward reach, shoulder_side for out/in. "
            "Use center for a neutral joint. Never infer a numeric pulse."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "positions": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "joint": {"type": "string", "enum": list(JOINT_IDS)},
                            "servo_id": {
                                "type": "integer",
                                "enum": sorted(set(JOINT_IDS.values())),
                                "description": "Arm bus servo ID. Provide a servo ID or a joint name.",
                            },
                            "target": {"anyOf": [
                                {"type": "integer"},
                                {"type": "string", "enum": list(POSE_KEYS)},
                                {
                                    "type": "object",
                                    "description": "A fractional move between two named targets for this joint.",
                                    "properties": {
                                        "start": {"type": "string", "enum": list(POSE_KEYS)},
                                        "end": {"type": "string", "enum": list(POSE_KEYS)},
                                        "fraction": {"type": "number", "minimum": 0, "maximum": 1},
                                    },
                                    "required": ["start", "end", "fraction"],
                                    "additionalProperties": False,
                                },
                            ]},
                        },
                        "required": ["target"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["positions"],
            "additionalProperties": False,
        },
    },
]
TOOL_NAMES = {tool["name"] for tool in TOOL_SCHEMAS}
PHRASES = (
    "turn tony pie head left", "turn tony pie head right",
    "tony pie look up", "tony pie look down", "center tony pie head",
    "open tony pie left hand", "close tony pie right hand",
    "move tony pie arm forward", "move tony pie arms out to the sides",
    "raise right hand over the head to say hi", "raise both hands", "shake hands",
)


class TonyPiUpperBody:
    def __init__(
        self, client: LocalMCPClient | None, *, dry_run: bool = False,
    ):
        self.client = client
        self.dry_run = dry_run

    @classmethod
    def from_settings(cls, settings: dict[str, str], *, dry_run: bool) -> TonyPiUpperBody:
        if dry_run:
            return cls(None, dry_run=True)
        script = Path(__file__).resolve().parents[3] / "tonypi_mcp.py"
        combined_port = settings.get("TONYPI_HH_PORT", "8084")
        client = LocalMCPClient(StdioServerParameters(
            command=sys.executable, args=[str(script)],
            env={
                "TONYPI_HOST": settings.get("TONYPI_HOST", "192.168.1.9"),
                "TONYPI_HEAD_PORT": settings.get("TONYPI_HEAD_PORT", combined_port),
                "TONYPI_HH_PORT": combined_port,
                "TONYPI_ACTION_PORT": settings.get("TONYPI_ACTION_PORT", "8082"),
            },
        ))
        return cls(client)

    def close(self) -> None:
        if self.client is not None:
            self.client.close()

    def execute(self, name: str, arguments: dict, cancel: Event) -> str:
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if name == TOOL_NAME:
            return self._arm_motion(arguments, cancel)
        if name == "tonypi_set_head" and set(arguments) == {"pan", "tilt"}:
            pan, tilt = arguments["pan"], arguments["tilt"]
            if any(type(pulse) is not int or not 1000 <= pulse <= 2000
                   for pulse in (pan, tilt)):
                return ToolFailure("Head pan and tilt must each be integer pulses from 1000 to 2000.")
            remote_name, payload, label = (
                "move_head", {"pan": pan, "tilt": tilt},
                f"set head pan to {pan} and tilt to {tilt}",
            )
        elif name == "tonypi_set_gripper" and set(arguments) == {"hand", "state"}:
            hand, state = arguments["hand"], arguments["state"]
            if hand not in ("left", "right") or state not in ("open", "close"):
                return ToolFailure("Choose a hand and say open or close.")
            remote_name, payload, label = "set_gripper", arguments, f"{state} the {hand} gripper"
        elif name == "tonypi_move_arms" and set(arguments) == {"positions"}:
            remote_name, payload, label = "position_arms", arguments, "move the requested arm joints"
        else:
            return ToolFailure("That upper-body command is unavailable.")

        if self.dry_run:
            return f"Dry run: would {label} on TonyPi."
        body = self._call(remote_name, payload, label, cancel)
        if isinstance(body, ToolFailure):
            return body
        if remote_name == "position_arms":
            pulses = body.get("pulses")
            if not isinstance(pulses, dict) or not pulses:
                return ToolFailure("TonyPi did not return the arm pulse targets.")
            return "TonyPi accepted these arm pulse targets: " + json.dumps(pulses)
        return f"TonyPi's head and hand service accepted the request to {label}."

    def _call(self, remote_name: str, payload: dict, label: str, cancel: Event) -> dict | ToolFailure:
        if self.client is None:
            return ToolFailure("TonyPi's MCP provider is unavailable.")
        try:
            result = self.client.call(remote_name, payload, cancel)
        except MCPUnavailable as error:
            return ToolFailure(f"I couldn't confirm TonyPi's request to {label}. {error}")

        body = result.structuredContent
        if body is None:
            text = next((block.text for block in result.content if isinstance(block, TextContent)), "")
            try:
                body = json.loads(text)
            except ValueError:
                body = None
        if isinstance(body, dict) and "ok" not in body:
            body = body.get("result")
        if remote_name == "position_arms" and isinstance(body, dict) and body.get("validation_error"):
            return ToolFailure(body["validation_error"])
        if result.isError or not isinstance(body, dict) or body.get("ok") is not True:
            return ToolFailure(f"TonyPi's head and hand service did not confirm the request to {label}.")
        data = body.get("data")
        if isinstance(data, dict) and (data.get("ok") is False or data.get("success") is False):
            return ToolFailure(f"TonyPi's head and hand service rejected the request to {label}.")
        return body

    def _arm_motion(self, arguments: dict, cancel: Event) -> str:
        try:
            frames = compile_plan(arguments)
        except ValueError as error:
            logger.info("Rejected TonyPi arm motion: %s", error)
            return ToolFailure(str(error))
        logger.info("Validated TonyPi arm motion plan %s", arguments)
        if self.dry_run:
            return "Dry run: " + json.dumps([
                {"servos": pulses, "duration_ms": duration} for pulses, duration in frames
            ])

        for pulses, duration in frames:
            if cancel.is_set():
                return ToolFailure("Workflow stopped.")
            if pulses:
                payload = {"servos": {str(motor): pulse for motor, pulse in pulses.items()},
                           "duration_ms": duration}
                logger.info("Sending TonyPi arm frame %s", payload)
                result = self._call("move_servos", payload, "move the arm joints", cancel)
                if isinstance(result, ToolFailure):
                    return result
                reported = _reported_joints(result)
                if any(reported.get(motor, {}).get("target") != pulse
                       for motor, pulse in pulses.items()):
                    return ToolFailure("TonyPi did not acknowledge the exact arm targets.")
            if cancel.wait(duration / 1000):
                return ToolFailure("Workflow stopped.")
        return "TonyPi acknowledged the arm motion targets."


def _reported_joints(body: dict) -> dict:
    data = body.get("data")
    if not isinstance(data, dict):
        return {}
    hands = data.get("hands", data)
    joints = hands.get("joints") if isinstance(hands, dict) else None
    if not isinstance(joints, dict):
        return {}
    return {entry["id"]: entry for entry in joints.values()
            if isinstance(entry, dict) and type(entry.get("id")) is int}
