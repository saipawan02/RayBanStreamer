"""RoSPug skill registered with the voice agent."""

from threading import Event
import time
from urllib.parse import urlsplit

from workflow import ToolFailure

from .tools import RoSPugTools


TOOL_SCHEMAS = [
    {"type": "function", "name": "rospug_help",
     "description": "Answer a question about RoSPug's available capabilities and commands using its published skill instructions. "
                    "Use this for any question about what RoSPug can do; this never moves the robot.",
     "parameters": {"type": "object", "properties": {
         "question": {"type": "string", "description": "The user's question about RoSPug capabilities."},
     }, "required": ["question"]}},
    {"type": "function", "name": "rospug_capabilities",
     "description": "REQUIRED for any question asking what RoSPug can do or what actions are available. "
                    "Use this for questions such as 'what all can RoSPug do', "
                    "'what can the robot dog do', or 'what commands does RoSPug support'. "
                    "It returns the robot's published skill instructions without moving it.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "rospug_status",
     "description": "Check whether RoSPug is reachable and read its live robot status through MCP. "
                    "Use for any RoSPug question, including questions about what it can do, "
                    "as well as connection or state questions, and before and after actions.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "rospug_health",
     "description": "Check RoSPug's HTTP health endpoint.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "rospug_read_skill",
     "description": "Read the RoSPug robot's own instructions from /skill.md.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "rospug_list_tools",
     "description": "Discover RoSPug MCP tools, descriptions and input schemas before an action.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "rospug_call_tool",
     "description": "Call one RoSPug MCP tool using its exact schema. The adapter discovers the live schema automatically if needed.",
     "parameters": {"type": "object", "properties": {
         "tool_name": {"type": "string"},
         "arguments": {"type": "object", "description": "Arguments required by the MCP tool."},
     }, "required": ["tool_name", "arguments"]}},
]


class RoSPugSkill:
    identifier = "rospug"
    target_aliases = ("rospug", "ros pug")
    visual_description = (
        "RoSPug is a quadruped: a low, horizontal silver "
        "robot with four long jointed legs and small dark feet. A camera points "
        "forward from the front of the body, a short black cylindrical LiDAR sits "
        "above it, and a rectangular metal computer enclosure sits on its back. "
        "The four-legged body is the strongest cue. Exposed servos or a camera "
        "alone do not distinguish it from TonyPi."
    )
    visually_identifiable = True
    phrases = ("rospug", "ros pug", "rospug status", "is rospug connected",
               "what can rospug do")
    tool_schemas = TOOL_SCHEMAS

    def __init__(self, base_url: str, *, token: str = "", dry_run: bool = False):
        parsed = urlsplit(base_url)
        if (parsed.scheme not in {"http", "https"} or not parsed.netloc
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("ROSPUG_URL must be an HTTP origin such as http://192.168.1.5:8765")
        self.tools = RoSPugTools(base_url, token=token, dry_run=dry_run)
        self._connected = False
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
            "For RoSPug connection and status questions, use `rospug_status`. "
            "It calls RoSPug's own MCP `robot_status` tool. For RoSPug actions, "
            "use `rospug_call_tool` (which discovers live MCP schemas if needed); never use TonyPi tools "
            "for a RoSPug request. Read the robot's live /skill.md instructions; "
            "call robot_status before and after actions.\n\n"
            + (self._instructions_cache or
               "RoSPug instructions are temporarily unavailable. Use rospug_read_skill "
               "before planning a new action.")
        )

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def context(self) -> str:
        state = "identified and reachable" if self._connected else "availability unchecked"
        return f"RoSPug configured at {self.tools.base_url}; {state}"

    def start(self) -> str:
        result = self.tools.status(Event())
        if isinstance(result, ToolFailure):
            return result
        self._connected = True
        return "RoSPug is reachable."

    def reset(self) -> None:
        self.tools._schemas.clear()
        self._connected = False
        self._instructions_cache = ""
        self._instructions_checked_at = 0.0

    def execute(self, name: str, arguments: dict) -> str:
        return self.execute_step(name, arguments, Event())

    def execute_step(self, name: str, arguments: dict, cancel: Event) -> str:
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if name == "rospug_help" and set(arguments) == {"question"}:
            if isinstance(arguments["question"], str) and arguments["question"].strip():
                return self.tools.read_skill()
        if name == "rospug_call_tool" and set(arguments) == {"tool_name", "arguments"}:
            tool_name, payload = arguments["tool_name"], arguments["arguments"]
            if isinstance(tool_name, str) and isinstance(payload, dict):
                return self.tools.call_tool(tool_name, payload, cancel)
        elif not arguments:
            if name == "rospug_capabilities":
                return self.tools.read_skill()
            if name == "rospug_status":
                return self.tools.status(cancel)
            if name == "rospug_health":
                return self.tools.health()
            if name == "rospug_read_skill":
                return self.tools.read_skill()
            if name == "rospug_list_tools":
                return self.tools.list_tools()
        return ToolFailure("That RoSPug command is unavailable.")


def create_skill(settings: dict[str, str], *, dry_run: bool) -> RoSPugSkill:
    return RoSPugSkill(settings.get("ROSPUG_URL", "http://192.168.1.5:8765"),
                       token=settings.get("ROSPUG_TOKEN", ""), dry_run=dry_run)
