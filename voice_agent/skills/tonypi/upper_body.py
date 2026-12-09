"""Voice-safe status, head and gripper controls backed by the TonyPi MCP server."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from threading import Event

from mcp import StdioServerParameters
from mcp.types import TextContent

from skills.mcp_client import LocalMCPClient, MCPUnavailable
from workflow import ToolFailure

HEAD_STEP = 5.0
DIRECTIONS = {
    "left": {"d_pan": -HEAD_STEP},
    "right": {"d_pan": HEAD_STEP},
    "up": {"d_tilt": HEAD_STEP},
    "down": {"d_tilt": -HEAD_STEP},
}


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
    _tool("tonypi_get_actuator_status", "Read TonyPi's head and upper-body actuator status."),
    _tool(
        "tonypi_look", "Move TonyPi's head one small step without turning the body, or center it.",
        direction=[*DIRECTIONS, "center"],
    ),
    _tool("tonypi_set_gripper", "Open or close one TonyPi gripper.", hand=["left", "right"],
          state=["open", "close"]),
]
TOOL_NAMES = {tool["name"] for tool in TOOL_SCHEMAS}
PHRASES = (
    "tony pie head status", "turn tony pie head left", "turn tony pie head right",
    "tony pie look up", "tony pie look down", "center tony pie head",
    "open tony pie left hand", "close tony pie right hand",
)


class TonyPiUpperBody:
    def __init__(self, client: LocalMCPClient | None, *, dry_run: bool = False):
        self.client = client
        self.dry_run = dry_run

    @classmethod
    def from_settings(cls, settings: dict[str, str], *, dry_run: bool) -> TonyPiUpperBody:
        if dry_run:
            return cls(None, dry_run=True)
        script = Path(__file__).resolve().parents[3] / "tonypi_mcp.py"
        client = LocalMCPClient(StdioServerParameters(
            command=sys.executable, args=[str(script)],
            env={
                "TONYPI_IP": settings.get("TONYPI_HOST", "192.168.1.9"),
                "TONYPI_HH_PORT": settings.get("TONYPI_HH_PORT", "8084"),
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
        read_status = name == "tonypi_get_actuator_status"
        if read_status and not arguments:
            remote_name, payload, label = "get_status", {}, "read head and gripper status"
        elif name == "tonypi_look" and set(arguments) == {"direction"}:
            direction = arguments["direction"]
            if direction == "center":
                remote_name, payload, label = "center_head", {}, "center the head"
            elif isinstance(direction, str) and direction in DIRECTIONS:
                remote_name, payload, label = "move_head", DIRECTIONS[direction], f"look {direction}"
            else:
                return ToolFailure("Choose a supported head direction.")
        elif name == "tonypi_set_gripper" and set(arguments) == {"hand", "state"}:
            hand, state = arguments["hand"], arguments["state"]
            if hand not in ("left", "right") or state not in ("open", "close"):
                return ToolFailure("Choose a hand and say open or close.")
            remote_name, payload, label = "set_gripper", arguments, f"{state} the {hand} gripper"
        else:
            return ToolFailure("That upper-body command is unavailable.")

        if self.dry_run:
            return f"Dry run: would {label} on TonyPi."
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
        if result.isError or not isinstance(body, dict) or body.get("ok") is not True:
            return ToolFailure(f"TonyPi's head and hand service did not confirm the request to {label}.")
        data = body.get("data")
        if isinstance(data, dict) and (data.get("ok") is False or data.get("success") is False):
            return ToolFailure(f"TonyPi's head and hand service rejected the request to {label}.")
        if read_status:
            if not isinstance(data, dict):
                return ToolFailure("TonyPi did not return readable actuator status.")
            return "TonyPi actuator status: " + json.dumps(data, ensure_ascii=True)[:640]
        return f"TonyPi's head and hand service accepted the request to {label}."
