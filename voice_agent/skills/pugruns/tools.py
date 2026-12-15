"""Read-only HTTP and MCP access to RoSPug run reports."""

from __future__ import annotations

import asyncio
import base64
import json
from threading import Event
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from jsonschema import Draft202012Validator, SchemaError
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from workflow import ToolFailure, ToolImageResult


REPORT_TOOLS = frozenset({
    "last_run", "current_run", "list_runs", "get_run", "what_happened_at",
    "place_history", "crowd_report", "search_events", "get_snapshot",
    "ask_runs", "server_status",
})


class PugRunsTools:
    def __init__(self, base_url: str, *, token: str = "", dry_run: bool = False,
                 timeout: float = 45):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.dry_run = dry_run
        self.timeout = timeout
        self._schemas: dict[str, dict] = {}

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def _read(self, path: str) -> str:
        request = Request(f"{self.base_url}{path}", headers=self._headers())
        with urlopen(request, timeout=min(self.timeout, 8)) as response:
            return response.read(65537).decode("utf-8")[:65536]

    def health(self) -> str:
        try:
            body = self._read("/health")
            status = json.loads(body)
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeError, ValueError) as error:
            return ToolFailure(f"PugRuns health check failed: {type(error).__name__}")
        if not isinstance(status, dict) or status.get("ok") is not True:
            return ToolFailure(f"PugRuns reports unhealthy: {body[:500]}")
        return body[:2000]

    def read_skill(self) -> str:
        try:
            body = self._read("/skill.md")
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeError) as error:
            return ToolFailure(f"Could not read PugRuns instructions: {type(error).__name__}")
        return body if body.strip() else ToolFailure("PugRuns returned empty instructions.")

    async def _list_tools(self) -> list[dict]:
        async with asyncio.timeout(self.timeout):
            async with streamablehttp_client(f"{self.base_url}/mcp",
                                             headers=self._headers()) as streams:
                async with ClientSession(*streams[:2]) as session:
                    await session.initialize()
                    result = await session.list_tools()
                    return [{"name": tool.name, "description": tool.description or "",
                             "input_schema": tool.inputSchema} for tool in result.tools
                            if tool.name in REPORT_TOOLS]

    def list_tools(self) -> str:
        try:
            tools = asyncio.run(self._list_tools())
        except Exception as error:
            return ToolFailure(f"Could not discover PugRuns MCP tools: {type(error).__name__}")
        self._schemas = {tool["name"]: tool["input_schema"] for tool in tools}
        return json.dumps(tools, ensure_ascii=False)

    async def _call(self, name: str, arguments: dict) -> object:
        async with asyncio.timeout(self.timeout):
            async with streamablehttp_client(f"{self.base_url}/mcp",
                                             headers=self._headers()) as streams:
                async with ClientSession(*streams[:2]) as session:
                    await session.initialize()
                    return await session.call_tool(name, arguments)

    def call_tool(self, name: str, arguments: dict, cancel: Event) -> str | ToolImageResult:
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if name not in REPORT_TOOLS:
            return ToolFailure(f"PugRuns report tool {name} is unavailable.")
        if name not in self._schemas:
            discovered = self.list_tools()
            if isinstance(discovered, ToolFailure):
                return discovered
        schema = self._schemas.get(name)
        if schema is None:
            return ToolFailure(f"PugRuns MCP does not offer {name}.")
        try:
            if not Draft202012Validator(schema).is_valid(arguments):
                return ToolFailure("PugRuns arguments do not match the live MCP schema.")
        except (SchemaError, TypeError, ValueError):
            return ToolFailure("PugRuns returned an invalid MCP tool schema.")
        if self.dry_run:
            return f"Dry run: would read PugRuns {name} with {json.dumps(arguments)}."
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        try:
            result = asyncio.run(self._call(name, arguments))
        except Exception as error:
            return ToolFailure(f"PugRuns did not answer {name}: {type(error).__name__}")
        if result.isError:
            details = " ".join(getattr(block, "text", "") for block in result.content)
            return ToolFailure(f"PugRuns rejected {name}: {details[:500]}")
        images = [block for block in result.content if getattr(block, "type", "") == "image"]
        texts = [getattr(block, "text", "") for block in result.content
                 if getattr(block, "type", "") == "text"]
        if images:
            image = images[0]
            if getattr(image, "mimeType", "") != "image/jpeg":
                return ToolFailure("PugRuns returned an unsupported snapshot format.")
            try:
                jpeg = base64.b64decode(image.data, validate=True)
            except ValueError:
                return ToolFailure("PugRuns returned an unreadable snapshot.")
            caption = " ".join(texts).strip()[:12000]
            return ToolImageResult(f"Archived RoSPug run snapshot (not a live camera view): {caption}", jpeg)
        body = result.structuredContent
        if isinstance(body, dict) and set(body) == {"result"}:
            body = body["result"]
        if isinstance(body, str):
            text = body
        elif body is not None:
            text = json.dumps(body, ensure_ascii=False)
        else:
            text = " ".join(texts).strip()
        return text[:20000] if text else ToolFailure(f"PugRuns {name} returned no report.")
