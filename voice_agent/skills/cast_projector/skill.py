"""Projector skill registered with the glasses voice agent."""
from pathlib import Path

from .tools import CastProjectorTools

PHRASES = (
    "project sample",
    "cast sample",
    "show welcome slide",
    "project welcome slide",
    "start projector",
    "stop projection",
    "stop projector",
    "projector status",
)

TOOLS = [
    {
        "type": "function",
        "name": "start_cast_projector",
        "description": "Start Google Cast tab mirroring of the Makers Lab welcome slide",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "stop_cast_projector",
        "description": "Stop the active Google Cast projector session",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "cast_projector_status",
        "description": "Report whether the Google Cast projector session is active",
        "parameters": {"type": "object", "properties": {}},
    },
]


class CastProjectorSkill:
    identifier = "cast_projector"
    visual_description = "A Dangbei DBOX02 projector or a projected Makers Lab welcome slide."

    def __init__(self, *, sink_name: str = "DBOD02"):
        self.tools = CastProjectorTools(sink_name=sink_name)
        self.phrases = PHRASES
        self.tool_schemas = TOOLS

    @property
    def instructions(self) -> str:
        instructions = Path(__file__).with_name("skills.md").read_text(encoding="utf-8")
        if not instructions.strip():
            raise ValueError("Projector skill instructions are empty")
        return instructions

    @property
    def connected(self) -> bool:
        return self.tools.active

    @property
    def context(self) -> str:
        return "Projector cast active" if self.connected else "Projector cast inactive"

    def reset(self) -> None:
        self.tools.stop_cast_projector()

    def local_choice(self, command: str):
        if command in (
            "project sample", "cast sample", "show welcome slide",
            "project welcome slide", "start projector",
        ):
            return "start_cast_projector", {}
        if command in ("stop projection", "stop projector"):
            return "stop_cast_projector", {}
        if command == "projector status":
            return "cast_projector_status", {}
        return None

    def start(self) -> str:
        return self.execute("start_cast_projector", {})

    def execute(self, name: str, arguments: dict) -> str:
        if not isinstance(arguments, dict) or arguments:
            return "That projector command is not available."
        handlers = {
            "start_cast_projector": self.tools.start_cast_projector,
            "stop_cast_projector": self.tools.stop_cast_projector,
            "cast_projector_status": self.tools.cast_projector_status,
        }
        if name in handlers:
            return handlers[name]()
        return "That projector command is not available."
