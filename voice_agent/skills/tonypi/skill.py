"""TonyPi skill registered with the voice agent."""
from pathlib import Path
from threading import Event

from workflow import ToolFailure

from .tools import ACTION_NAMES, TonyPiTools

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

    def __init__(self, host: str, *, dry_run: bool = False, password: str | None = None):
        self.tools = TonyPiTools(host, dry_run=dry_run, password=password)
        self.phrases = PHRASES
        self.tool_schemas = TOOLS
        # Other skills can consume this without duplicating robot configuration.
        self.stream_resources = [{
            "name": "TonyPi camera",
            "aliases": ("tonypi", "tony pie", "tony pi"),
            "url": f"http://{host}:8081/stream",
        }]

    @property
    def instructions(self) -> str:
        instructions = Path(__file__).with_name("skills.md").read_text(encoding="utf-8")
        if not instructions.strip():
            raise ValueError("TonyPi skill instructions are empty")
        return instructions

    @property
    def connected(self) -> bool:
        return self.tools.connected

    @property
    def context(self) -> str:
        return "TonyPi connected" if self.connected else "No robot connected"

    def reset(self) -> None:
        self.tools.reset()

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
    return TonyPiSkill(
        settings.get("TONYPI_HOST", "192.168.1.9"), dry_run=dry_run,
        password=settings.get("TONYPI_SSH_PASSWORD"),
    )
