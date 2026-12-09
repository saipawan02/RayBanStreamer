"""TonyPi skill registered with the voice agent."""
from pathlib import Path
from threading import Event

from workflow import ToolFailure

from .target_approach import PHRASES as TARGET_PHRASES
from .target_approach import TOOL_NAMES as TARGET_NAMES
from .target_approach import TOOL_SCHEMAS as TARGET_TOOLS
from .target_approach import TargetNavigator, TargetSettings, snapshot
from .tools import ACTION_NAMES, TonyPiTools
from .upper_body import PHRASES as MCP_PHRASES
from .upper_body import TOOL_NAMES as MCP_NAMES
from .upper_body import TOOL_SCHEMAS as MCP_TOOLS
from .upper_body import TonyPiUpperBody

PHRASES = (
    "connect tony pie", "connect to tony pie", "disconnect tony pie",
    "move forward", "go forward",
    "move backward", "go backward", "turn left", "turn right", "stand",
    "stop", "stop robot", "wave", "what robot is connected", "robot status",
)
TOOLS = [
    {"type": "function", "name": name, "description": description,
     "parameters": {"type": "object", "properties": {}}}
    for name, description in (
        ("connect_tonypi", "Connect TonyPi"),
        ("disconnect_tonypi", "Stop and disconnect TonyPi"),
        ("robot_status", "Report robot status"),
    )
]
TOOLS.append({
    "type": "function", "name": "robot_action", "description": "Perform a TonyPi action",
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": list(ACTION_NAMES)}},
        "required": ["action"]},
})


class TonyPiSkill:
    identifier = "tonypi"
    vision_tools = frozenset({"robot_action"})
    vision_phrases = frozenset({
        "wave", "move forward", "go forward", "move backward", "go backward",
        "turn left", "turn right",
    })
    local_tools = frozenset({"connect_tonypi", "disconnect_tonypi", "robot_status", "robot_action"})
    visual_description = (
        "A white and black humanoid robot with a single round camera lens on its "
        "small, boxy head. Its broad angular white chest has a black heartbeat-line "
        "symbol. Exposed black rectangular servos and silver metal brackets form "
        "the arm and leg joints. It has open claw-like hands and wide flat silver "
        "feet. Identify TonyPi only when several of these features are visible."
    )

    def __init__(
        self, host: str, *, dry_run: bool = False, password: str | None = None,
        upper_body: TonyPiUpperBody | None = None,
        target_settings: TargetSettings | None = None,
    ):
        self.tools = TonyPiTools(host, dry_run=dry_run, password=password)
        self.upper_body = upper_body
        self.phrases = PHRASES + (MCP_PHRASES if upper_body else ()) + (
            TARGET_PHRASES if target_settings else ()
        )
        if target_settings:
            self.phrases += tuple(
                f"{verb} {profile.name.lower()}"
                for profile in target_settings.profiles
                for verb in ("find", "go to", "stand next to")
            )
        self.tool_schemas = [
            *TOOLS, *(MCP_TOOLS if upper_body else ()), *(TARGET_TOOLS if target_settings else ()),
        ]
        camera_url = f"http://{host}:8081/stream"
        self.navigator = TargetNavigator(
            target_settings, self.tools, upper_body, lambda: snapshot(camera_url),
        ) if target_settings else None
        # Other skills can consume this without duplicating robot configuration.
        self.stream_resources = [{
            "name": "TonyPi camera",
            "aliases": ("tonypi", "tony pie", "tony pi"),
            "url": camera_url,
        }]

    @property
    def instructions(self) -> str:
        instructions = Path(__file__).with_name("skills.md").read_text(encoding="utf-8")
        if not instructions.strip():
            raise ValueError("TonyPi skill instructions are empty")
        if self.navigator and self.navigator.settings.profiles:
            profiles = ", ".join(profile.name for profile in self.navigator.settings.profiles)
            return instructions + f"\nConfigured visual target names: {profiles}.\n"
        return instructions

    @property
    def connected(self) -> bool:
        return self.tools.connected

    @property
    def context(self) -> str:
        return "TonyPi connected" if self.connected else "No robot connected"

    def reset(self) -> None:
        try:
            self.tools.reset()
        finally:
            if self.upper_body is not None:
                self.upper_body.close()

    def local_choice(self, command: str):
        if command in ("connect tony pie", "connect tonypi", "connect to tony pie", "connect to tonypi"):
            return "connect_tonypi", {}
        if command in ("disconnect tony pie", "disconnect tonypi"):
            return "disconnect_tonypi", {}
        if command in ("robot status", "what robot is connected"):
            return "robot_status", {}
        if command in ("stop", "stop robot", "stand"):
            return "robot_action", {"action": "stand"}
        return None

    def start(self) -> str:
        return self.execute("connect_tonypi", {})

    def execute(self, name: str, arguments: dict) -> str:
        return self.execute_step(name, arguments, Event())

    def emergency_stop(self) -> str:
        return self.tools.robot_action("stand")

    def execute_step(self, name: str, arguments: dict, cancel: Event) -> str:
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if not isinstance(arguments, dict):
            return "That command is not available."
        if self.navigator is not None and name in TARGET_NAMES:
            return self.navigator.execute(name, arguments, cancel)
        if self.upper_body is not None and name in MCP_NAMES:
            if name != "tonypi_get_actuator_status" and not self.connected:
                return ToolFailure("Connect to TonyPi before moving its head or grippers.")
            return self.upper_body.execute(name, arguments, cancel)
        if name == "robot_action" and set(arguments) == {"action"} and isinstance(arguments["action"], str):
            if arguments["action"] not in ACTION_NAMES:
                return "That TonyPi action is not available."
            if not self.connected:
                connection = self.tools.connect_tonypi()
                if not self.connected:
                    return connection
            return self.tools.robot_action(arguments["action"], cancel=cancel)
        handlers = {
            "connect_tonypi": self.tools.connect_tonypi,
            "disconnect_tonypi": self.tools.disconnect_tonypi,
            "robot_status": self.tools.robot_status,
        }
        if name in handlers and not arguments:
            return handlers[name]()
        return "That command is not available."


def create_skill(settings: dict[str, str], *, dry_run: bool) -> TonyPiSkill:
    upper_body = None
    if settings.get("TONYPI_MCP_ENABLED", "1") == "1":
        upper_body = TonyPiUpperBody.from_settings(settings, dry_run=dry_run)
    return TonyPiSkill(
        settings.get("TONYPI_HOST", "192.168.1.9"), dry_run=dry_run,
        password=settings.get("TONYPI_SSH_PASSWORD"),
        upper_body=upper_body,
        target_settings=TargetSettings.from_settings(settings),
    )
