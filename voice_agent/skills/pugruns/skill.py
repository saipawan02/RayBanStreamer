"""Register the remote, read-only RoSPug run-report service."""

import time
from threading import Event
from urllib.parse import urlsplit

from workflow import ToolFailure

from .tools import PugRunsTools, REPORT_TOOLS


TOOL_SCHEMAS = [
    {"type": "function", "name": "pugruns_health",
     "description": "Check whether the RoSPug run-report recorder is reachable.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "pugruns_read_skill",
     "description": "Read the report server's live instructions from /skill.md.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "pugruns_list_tools",
     "description": "List the report server's read-only MCP tools and their live argument schemas.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "pugruns_call_tool",
     "description": "Read one RoSPug run report or archived snapshot. Tools: last_run, current_run, "
                    "list_runs, get_run, what_happened_at, place_history, crowd_report, "
                    "search_events, get_snapshot, ask_runs, server_status. "
                    "The adapter discovers and validates the live MCP schema automatically.",
     "parameters": {"type": "object", "properties": {
         "tool_name": {"type": "string", "enum": sorted(REPORT_TOOLS)},
         "arguments": {"type": "object"},
     }, "required": ["tool_name", "arguments"]}},
]


class PugRunsSkill:
    identifier = "pugruns"
    description = "Read what RoSPug's camera saw during recorded runs; no robot control."
    tool_schemas = TOOL_SCHEMAS
    historical_images = True

    def __init__(self, base_url: str, *, token: str = "", dry_run: bool = False):
        parsed = urlsplit(base_url)
        if (parsed.scheme not in {"http", "https"} or not parsed.netloc
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("PUGRUNS_URL must be an HTTP origin")
        self.tools = PugRunsTools(base_url, token=token, dry_run=dry_run)
        self._instructions_cache = ""
        self._instructions_checked_at = 0.0

    @property
    def instructions(self) -> str:
        if not self._instructions_checked_at or time.monotonic() - self._instructions_checked_at > 60:
            remote = self.tools.read_skill()
            self._instructions_checked_at = time.monotonic()
            if not isinstance(remote, ToolFailure):
                self._instructions_cache = remote
        return (
            "For questions about what RoSPug saw on a run, use pugruns_call_tool. "
            "Use the report tools for past observations and the rospug skill for live robot "
            "status or movement. Reports show only the robot's camera view; identify unseen "
            "places and uncertainty. Archived snapshots are historical, not live views.\n\n"
            + (self._instructions_cache or
               "PugRuns instructions are temporarily unavailable. Read pugruns_read_skill "
               "before interpreting a report.")
        )

    @property
    def context(self) -> str:
        return f"Read-only run reports configured at {self.tools.base_url}"

    def reset(self) -> None:
        self.tools._schemas.clear()
        self._instructions_cache = ""
        self._instructions_checked_at = 0.0

    def execute(self, name: str, arguments: dict):
        return self.execute_step(name, arguments, Event())

    def execute_step(self, name: str, arguments: dict, cancel: Event):
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if name == "pugruns_call_tool" and set(arguments) == {"tool_name", "arguments"}:
            tool_name, payload = arguments["tool_name"], arguments["arguments"]
            if isinstance(tool_name, str) and isinstance(payload, dict):
                return self.tools.call_tool(tool_name, payload, cancel)
        elif not arguments:
            if name == "pugruns_health":
                return self.tools.health()
            if name == "pugruns_read_skill":
                return self.tools.read_skill()
            if name == "pugruns_list_tools":
                return self.tools.list_tools()
        return ToolFailure("That PugRuns report command is unavailable.")


def create_skill(settings: dict[str, str], *, dry_run: bool) -> PugRunsSkill:
    return PugRunsSkill(settings.get("PUGRUNS_URL", "http://192.168.1.6:8010"),
                        token=settings.get("PUGRUNS_TOKEN", ""), dry_run=dry_run)
