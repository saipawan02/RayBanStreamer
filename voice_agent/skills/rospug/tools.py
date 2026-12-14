"""HTTP and streamable HTTP MCP access for RoSPug."""

from __future__ import annotations

import asyncio
import json
from threading import Event
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from jsonschema import Draft202012Validator, SchemaError
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from workflow import ToolFailure


class RoSPugTools:
    READ_ONLY_TOOLS = frozenset({"robot_status", "list_places", "mission_status", "dock_status"})

    def __init__(self, base_url: str, *, dry_run: bool = False, timeout: float = 12):
        self.base_url = base_url.rstrip("/")
        self.dry_run = dry_run
        self.timeout = timeout
        self._schemas: dict[str, dict] = {}

    def _read(self, path: str) -> str:
        with urlopen(f"{self.base_url}{path}", timeout=min(self.timeout, 5)) as response:
            return response.read(32769).decode("utf-8")[:32768]

    def health(self) -> str:
        try:
            body = self._read("/health")
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeError) as error:
            return ToolFailure(f"RoSPug health check failed: {error}")
        try:
            status = json.loads(body)
        except ValueError:
            status = None
        if isinstance(status, dict) and (
            status.get("ok") is False or status.get("healthy") is False
            or status.get("status") in ("error", "unhealthy")
        ):
            return ToolFailure(f"RoSPug reports unhealthy: {body[:500]}")
        return f"RoSPug health: {body[:1000]}"

    def read_skill(self) -> str:
        try:
            body = self._read("/skill.md")
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeError) as error:
            return ToolFailure(f"Could not read RoSPug instructions: {error}")
        if not body.strip():
            return ToolFailure("RoSPug returned empty skill instructions.")
        return body

    async def _list_tools(self) -> list[dict]:
        async with asyncio.timeout(self.timeout):
            async with streamablehttp_client(f"{self.base_url}/mcp") as streams:
                async with ClientSession(*streams[:2]) as session:
                    await session.initialize()
                    result = await session.list_tools()
                    return [
                        {"name": tool.name, "description": tool.description or "",
                         "input_schema": tool.inputSchema}
                        for tool in result.tools
                    ]

    def list_tools(self) -> str:
        try:
            tools = asyncio.run(self._list_tools())
        except Exception as error:
            return ToolFailure(f"Could not discover RoSPug MCP tools: {type(error).__name__}")
        self._schemas = {tool["name"]: tool["input_schema"] for tool in tools}
        return json.dumps(tools, ensure_ascii=False)

    def status(self, cancel: Event) -> str:
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if self.dry_run:
            return "Dry run: would call RoSPug MCP robot_status."
        try:
            result = asyncio.run(self._call("robot_status", {}))
        except Exception as error:
            return ToolFailure(f"Could not reach RoSPug MCP status: {type(error).__name__}")
        return self._result("robot_status", result)

    async def _call(self, name: str, arguments: dict) -> object:
        async with asyncio.timeout(self.timeout):
            async with streamablehttp_client(f"{self.base_url}/mcp") as streams:
                async with ClientSession(*streams[:2]) as session:
                    await session.initialize()
                    return await session.call_tool(name, arguments)

    def call_tool(self, name: str, arguments: dict, cancel: Event) -> str:
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if name not in self._schemas:
            return ToolFailure("Discover RoSPug's MCP tools before selecting an action.")
        schema = self._schemas[name]
        try:
            if not Draft202012Validator(schema).is_valid(arguments):
                return ToolFailure("RoSPug MCP arguments do not match the discovered schema.")
        except (SchemaError, TypeError, ValueError):
            return ToolFailure("RoSPug returned an invalid MCP tool schema.")
        if self.dry_run:
            return f"Dry run: would call RoSPug MCP tool {name} with {json.dumps(arguments)}."
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if name not in self.READ_ONLY_TOOLS:
            before = self.status(cancel)
            if isinstance(before, ToolFailure):
                return ToolFailure(f"RoSPug status failed before {name}: {before}")
        try:
            result = asyncio.run(self._call(name, arguments))
        except Exception as error:
            return ToolFailure(f"RoSPug did not confirm {name}: {type(error).__name__}")
        outcome = self._result(name, result)
        if isinstance(outcome, ToolFailure) or name in self.READ_ONLY_TOOLS:
            return outcome
        after = self.status(cancel)
        if isinstance(after, ToolFailure):
            return ToolFailure(f"RoSPug reported {name}: {outcome}. Follow-up status failed: {after}")
        return f"RoSPug reported {name}: {outcome}. Follow-up status: {after}"

    @staticmethod
    def _result(name: str, result: object) -> str:
        if result.isError:
            details = " ".join(getattr(block, "text", "") for block in result.content)
            return ToolFailure(f"RoSPug rejected {name}: {details[:500]}")
        if result.structuredContent is not None:
            body = result.structuredContent
            if isinstance(body, dict) and (body.get("ok") is False or body.get("success") is False):
                return ToolFailure(f"RoSPug rejected {name}: {json.dumps(body)[:500]}")
            return json.dumps(body, ensure_ascii=False)[:2000]
        details = " ".join(getattr(block, "text", "") for block in result.content)
        try:
            body = json.loads(details)
        except ValueError:
            body = None
        if isinstance(body, dict) and (body.get("ok") is False or body.get("success") is False):
            return ToolFailure(f"RoSPug rejected {name}: {details[:500]}")
        return details[:2000] or f"RoSPug MCP tool {name} returned no text."
