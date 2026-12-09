"""Run one local stdio MCP server behind the synchronous skill interface."""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import TimeoutError as FutureTimeout
from threading import Event, Lock, Thread
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class MCPUnavailable(RuntimeError):
    """The local MCP server or a tool call could not be verified."""


class LocalMCPClient:
    def __init__(self, parameters: StdioServerParameters, *, timeout: float = 12):
        self.parameters = parameters
        self.timeout = timeout
        self._lock = Lock()
        self._ready = Event()
        self._closing = Event()
        self._thread: Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._shutdown: asyncio.Event | None = None
        self._session: ClientSession | None = None
        self._tools: set[str] = set()

    async def _serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._shutdown = asyncio.Event()
        try:
            async with stdio_client(self.parameters) as streams:
                async with ClientSession(*streams) as session:
                    async with asyncio.timeout(self.timeout):
                        await session.initialize()
                        result = await session.list_tools()
                    self._tools = {tool.name for tool in result.tools}
                    self._session = session
                    self._ready.set()
                    if not self._closing.is_set():
                        await self._shutdown.wait()
        finally:
            self._session = None
            self._ready.set()

    def _worker(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception as error:
            print(f"MCP subprocess unavailable ({type(error).__name__}).", flush=True)
            self._ready.set()

    def call(self, name: str, arguments: dict[str, Any], cancel: Event):
        """Discover once, then make at most one call. Never retry a device operation."""
        deadline = time.monotonic() + self.timeout
        with self._lock:
            if cancel.is_set() or self._closing.is_set():
                raise MCPUnavailable("The MCP call was cancelled.")
            if self._thread is None or not self._thread.is_alive():
                self._ready.clear()
                self._thread = Thread(target=self._worker, daemon=True, name="local-mcp")
                self._thread.start()

        while not self._ready.wait(0.1):
            if cancel.is_set() or self._closing.is_set() or time.monotonic() >= deadline:
                raise MCPUnavailable("The MCP server did not become ready.")
        if self._session is None or self._loop is None:
            raise MCPUnavailable("The MCP subprocess could not start.")
        if name not in self._tools:
            raise MCPUnavailable("The requested tool is missing from the MCP server.")
        if cancel.is_set() or self._closing.is_set() or time.monotonic() >= deadline:
            raise MCPUnavailable("The MCP call was cancelled before dispatch.")

        session = self._session

        async def invoke():
            if cancel.is_set() or self._closing.is_set():
                raise MCPUnavailable("The MCP call was cancelled before dispatch.")
            return await session.call_tool(name, arguments)

        request = invoke()
        try:
            pending = asyncio.run_coroutine_threadsafe(request, self._loop)
        except RuntimeError as error:
            request.close()
            raise MCPUnavailable("The MCP subprocess disconnected.") from error
        try:
            while not cancel.is_set() and not self._closing.is_set() and time.monotonic() < deadline:
                try:
                    return pending.result(timeout=0.1)
                except FutureTimeout:
                    if pending.done():
                        raise
        except Exception as error:
            raise MCPUnavailable("The MCP tool did not confirm the request.") from error
        finally:
            if not pending.done():
                pending.cancel()
        raise MCPUnavailable("The MCP call stopped before a result was confirmed.")

    def close(self) -> None:
        self._closing.set()
        if self._loop is not None and self._shutdown is not None:
            try:
                self._loop.call_soon_threadsafe(self._shutdown.set)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(self.timeout + 1)
