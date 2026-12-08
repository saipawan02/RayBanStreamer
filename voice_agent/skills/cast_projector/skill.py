"""Projector skill registered with the glasses voice agent."""
from pathlib import Path
import re

from .tools import CastProjectorTools

PHRASES = (
    "project sample",
    "cast sample",
    "show welcome slide",
    "project welcome slide",
    "start projector",
    "start the projector",
    "stop the projector",
    "start casting",
    "stop casting",
    "cast something",
    "cast glasses stream",
    "cast camera stream",
    "cast dashboard",
    "cast live stream",
    "show live stream",
    "project live stream",
    "cast tonypi stream",
    "cast the stream from tony pie",
    "cast the stream from tonypi",
    "cast tony pie camera",
    "show the stream from tony pie",
    "project tonypi stream",
    "stop projection",
    "stop projector",
    "projector status",
)

TOOLS = [
    {
        "type": "function",
        "name": "start_cast_projector",
        "description": (
            "Cast a sample, local PDF/file, web page, or browser-compatible live "
            "stream to the projector"
        ),
        "parameters": {"type": "object", "properties": {
            "source": {
                "type": "string",
                "description": (
                    "The exact published stream name (for example TonyPi camera), sample, "
                    "glasses stream, or a URL or file path supplied by the user"
                ),
            },
        }, "required": ["source"]},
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
    local_tools = frozenset({"start_cast_projector", "stop_cast_projector", "cast_projector_status"})
    visual_description = "A Dangbei DBOX02 projector or a projected Makers Lab welcome slide."

    def __init__(
        self, *, sink_name: str = "DBOD02", tonypi_host: str = "192.168.1.9",
        dry_run: bool = False,
    ):
        self.tonypi_stream_url = f"http://{tonypi_host}:8081/stream"
        self.tools = CastProjectorTools(sink_name=sink_name, dry_run=dry_run)
        self.phrases = PHRASES
        self.tool_schemas = TOOLS
        self.stream_resources = []

    def bind_skills(self, skills) -> None:
        """Discover stream sources published by registered skills at startup."""
        self.stream_resources = [
            resource for skill in skills if skill is not self
            for resource in getattr(skill, "stream_resources", ())
        ]
        self.phrases = (*PHRASES, *(
            f"{verb} the stream from {alias}"
            for resource in self.stream_resources
            for alias in resource["aliases"]
            for verb in ("cast", "show", "project")
        ))

    def resolve_stream(self, source: str) -> str | None:
        words = re.sub(r"[^a-z0-9 ]", " ", source.lower())
        words = " ".join(words.split())
        matches = {
            resource["url"] for resource in self.stream_resources
            if any(re.search(r"\b" + re.escape(alias) + r"\b", words)
                   for alias in resource["aliases"])
        }
        return next(iter(matches)) if len(matches) == 1 else None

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
        for resource in self.stream_resources:
            for alias in resource["aliases"]:
                name = re.escape(alias)
                source = rf"(?:{name}(?: s)?(?: (?:stream|camera|video))?|(?:stream|camera|video) from {name})"
                if re.fullmatch(rf"(?:cast|project|show) (?:the )?{source}", command):
                    return "start_cast_projector", {"source": resource["url"]}
        if command in (
            "project sample", "cast sample", "show welcome slide",
            "project welcome slide", "start projector",
            "start the projector", "start casting", "cast something",
        ):
            return "start_cast_projector", {"source": "sample"}
        if command in ("cast glasses stream", "cast camera stream", "cast dashboard"):
            return "start_cast_projector", {"source": "http://localhost:8090"}
        if command in (
            "cast live stream", "show live stream", "project live stream",
            "cast tonypi stream", "project tonypi stream",
        ):
            return "start_cast_projector", {"source": self.tonypi_stream_url}
        for prefix in ("project ", "cast ", "show "):
            if command.startswith(prefix) and len(command) > len(prefix):
                source = command[len(prefix):].strip()
                if source.startswith(("http://", "https://")) or Path(source).is_file():
                    return "start_cast_projector", {"source": source}
        if command in ("stop projection", "stop projector", "stop the projector", "stop casting"):
            return "stop_cast_projector", {}
        if command == "projector status":
            return "cast_projector_status", {}
        return None

    def start(self) -> str:
        return self.execute("start_cast_projector", {"source": "sample"})

    def validate_request(self, name: str, arguments: dict, command: str) -> str | None:
        if name != "start_cast_projector":
            return None
        source = arguments.get("source")
        if not isinstance(source, str):
            return "Tell me which source to cast."
        if (source.lower() in {"sample", "glasses stream", "dashboard"}
                or self.resolve_stream(source)
                or any(source == resource["url"] for resource in self.stream_resources)):
            return None
        if source in command and (source.startswith(("http://", "https://")) or Path(source).is_file()):
            return None
        return "I couldn't find that casting source. Name a registered stream or provide its link."

    def execute(self, name: str, arguments: dict) -> str:
        if not isinstance(arguments, dict):
            return "That projector command is not available."
        handlers = {
            "stop_cast_projector": self.tools.stop_cast_projector,
            "cast_projector_status": self.tools.cast_projector_status,
        }
        if name == "start_cast_projector":
            source = arguments.get("source", "sample")
            if set(arguments) - {"source"} or not isinstance(source, str):
                return "That projector source is not available."
            if source.lower() in {"glasses stream", "dashboard"}:
                source = "http://localhost:8090"
            source = self.resolve_stream(source) or source
            return self.tools.start_cast_projector(source)
        if name in handlers:
            if arguments:
                return "That projector command is not available."
            return handlers[name]()
        return "That projector command is not available."


def create_skill(settings: dict[str, str], *, dry_run: bool) -> CastProjectorSkill:
    return CastProjectorSkill(
        sink_name=settings.get("CAST_SINK_NAME", "DBOD02"),
        tonypi_host=settings.get("TONYPI_HOST", "192.168.1.9"),
        dry_run=dry_run,
    )
