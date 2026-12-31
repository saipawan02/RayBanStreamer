"""Reachy Mini status, skill guide, and streamable HTTP MCP control."""

from __future__ import annotations

import asyncio
import json
import time
from threading import Event
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from jsonschema import Draft202012Validator, SchemaError
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from workflow import ToolFailure


CONTROL_TOOLS = frozenset({
    "get_status", "reconnect_reachy", "wake_up", "put_to_sleep", "get_volume",
    "set_volume", "set_camera", "set_microphone", "set_speaker",
})
READ_ONLY_TOOLS = frozenset({"get_status", "get_volume"})
QUEUED_ACTIONS = frozenset({"reconnect_reachy", "wake_up", "put_to_sleep"})


class ReachyMiniTools:
    def __init__(self, base_url: str, *, token: str = "", dry_run: bool = False,
                 timeout: float = 12):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.dry_run = dry_run
        self.timeout = timeout
        self.robot_connected = False
        self._schemas: dict[str, dict] = {}

    def reset(self) -> None:
        self.robot_connected = False
        self._schemas.clear()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def _read(self, path: str, *, limit: int = 32768) -> str:
        request = Request(f"{self.base_url}{path}", headers=self._headers())
        with urlopen(request, timeout=min(self.timeout, 5)) as response:
            return response.read(limit + 1).decode("utf-8")[:limit]

    def read_skill(self) -> str:
        try:
            guide = self._read("/skill.md")
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeError) as error:
            return ToolFailure(f"Could not read Reachy Mini instructions: {type(error).__name__}")
        return guide if guide.strip() else ToolFailure("Reachy Mini returned an empty skill guide.")

    def status_data(self, cancel: Event) -> dict | ToolFailure:
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        try:
            state = json.loads(self._read("/status", limit=65536))
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeError, ValueError) as error:
            return ToolFailure(f"Could not read Reachy Mini status: {type(error).__name__}")
        if not isinstance(state, dict) or not isinstance(state.get("robot"), dict):
            return ToolFailure("Reachy Mini returned an invalid status.")
        robot = state["robot"]
        self.robot_connected = bool(robot.get("connected", robot.get("linked", False)))
        return state

    def status(self, cancel: Event) -> str:
        state = self.status_data(cancel)
        if isinstance(state, ToolFailure):
            return state
        return json.dumps(state, ensure_ascii=False)[:12000]

    async def _list_tools(self) -> list[dict]:
        async with asyncio.timeout(self.timeout):
            async with streamablehttp_client(f"{self.base_url}/mcp",
                                             headers=self._headers()) as streams:
                async with ClientSession(*streams[:2]) as session:
                    await session.initialize()
                    result = await session.list_tools()
                    return [{"name": tool.name, "description": tool.description or "",
                             "input_schema": tool.inputSchema} for tool in result.tools
                            if tool.name in CONTROL_TOOLS]

    def list_tools(self) -> str:
        try:
            tools = asyncio.run(self._list_tools())
        except Exception as error:
            return ToolFailure(f"Could not discover Reachy Mini MCP tools: {type(error).__name__}")
        self._schemas = {tool["name"]: tool["input_schema"] for tool in tools}
        return json.dumps(tools, ensure_ascii=False)

    async def _call(self, name: str, arguments: dict) -> object:
        async with asyncio.timeout(self.timeout):
            async with streamablehttp_client(f"{self.base_url}/mcp",
                                             headers=self._headers()) as streams:
                async with ClientSession(*streams[:2]) as session:
                    await session.initialize()
                    return await session.call_tool(name, arguments)

    @staticmethod
    def _result(name: str, result: object) -> str:
        details = " ".join(getattr(block, "text", "") for block in result.content)
        if result.isError:
            return ToolFailure(f"Reachy Mini rejected {name}: {details[:500]}")
        body = result.structuredContent
        if isinstance(body, dict) and any(body.get(key) is False
                                           for key in ("ok", "success", "accepted")):
            return ToolFailure(f"Reachy Mini rejected {name}: {json.dumps(body)[:500]}")
        if body is not None:
            return json.dumps(body, ensure_ascii=False)[:12000]
        return details[:12000] or f"Reachy Mini MCP {name} returned no text."

    def _wait_for_action(self, name: str, before: dict, cancel: Event) -> str:
        prior = before["robot"].get("result")
        saw_busy = False
        deadline = time.monotonic() + 60
        latest = before
        while time.monotonic() < deadline:
            if cancel.wait(1):
                return ToolFailure("Workflow stopped while waiting for Reachy Mini.")
            latest = self.status_data(cancel)
            if isinstance(latest, ToolFailure):
                return latest
            robot = latest["robot"]
            if robot.get("busy") is not None:
                saw_busy = True
                continue
            result = robot.get("result")
            if result is not None and (saw_busy or result != prior):
                if isinstance(result, dict) and result.get("ok") is False:
                    return ToolFailure(f"Reachy Mini {name} failed: {json.dumps(result)[:500]}")
                return json.dumps(latest, ensure_ascii=False)[:12000]
        return ToolFailure(
            f"Reachy Mini accepted {name}, but completion was not confirmed within 60 seconds. "
            f"Current status: {json.dumps(latest, ensure_ascii=False)[:1500]}"
        )

    def call_tool(self, name: str, arguments: dict, cancel: Event) -> str:
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if name not in CONTROL_TOOLS:
            return ToolFailure(f"Reachy Mini control tool {name} is unavailable.")
        if name not in self._schemas:
            discovered = self.list_tools()
            if isinstance(discovered, ToolFailure):
                return discovered
        schema = self._schemas.get(name)
        if schema is None:
            return ToolFailure(f"Reachy Mini MCP does not offer {name}.")
        try:
            if not Draft202012Validator(schema).is_valid(arguments):
                return ToolFailure("Reachy Mini arguments do not match the live MCP schema.")
        except (SchemaError, TypeError, ValueError):
            return ToolFailure("Reachy Mini returned an invalid MCP schema.")
        if self.dry_run:
            return f"Dry run: would call Reachy Mini {name} with {json.dumps(arguments)}."
        before = None
        if name not in READ_ONLY_TOOLS:
            before = self.status_data(cancel)
            if isinstance(before, ToolFailure):
                return before
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        try:
            result = asyncio.run(self._call(name, arguments))
        except Exception as error:
            return ToolFailure(f"Reachy Mini did not confirm {name}: {type(error).__name__}")
        outcome = self._result(name, result)
        if isinstance(outcome, ToolFailure) or name in READ_ONLY_TOOLS:
            return outcome
        if name in QUEUED_ACTIONS:
            completed = self._wait_for_action(name, before, cancel)
            if isinstance(completed, ToolFailure):
                return completed
            return f"Reachy Mini {name}: {outcome}. Final status: {completed}"
        after = self.status(cancel)
        if isinstance(after, ToolFailure):
            return ToolFailure(f"Reachy Mini {name}: {outcome}. Follow-up status failed: {after}")
        return f"Reachy Mini {name}: {outcome}. Follow-up status: {after}"
