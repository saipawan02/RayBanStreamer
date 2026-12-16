"""TonyPi skill registered with the voice agent."""
import time
from pathlib import Path
from threading import Event

from workflow import ToolFailure, ToolFramesResult, ToolImageResult

from .actuators import arm_motor_reference
from .motion import TOOL_NAME as ARM_MOTION_TOOL
from .target_approach import PHRASES as TARGET_PHRASES
from .target_approach import TOOL_NAMES as TARGET_NAMES
from .target_approach import TOOL_SCHEMAS as TARGET_TOOLS
from .target_approach import (
    ObservationError, TargetNavigator, TargetSettings, snapshot, snapshot_jpeg,
)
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
    "capture tonypi stream", "what does tonypi see", "show me what tonypi sees",
    "what is in front of tonypi", "what is in front of you",
    "look through tonypi camera", "tonypi look around",
)
VISUAL_ACTIONS = ("turn_left", "turn_right", "forward_step")
SCAN_POSES = (
    ("left", 1750, 1500),
    ("right", 1250, 1500),
    ("up", 1500, 1750),
    ("down", 1500, 1250),
    ("center", 1500, 1500),
)
SCAN_SETTLE_SECONDS = 0.6
SCAN_TOOL = {
    "type": "function", "name": "tonypi_scan_surroundings",
    "description": "Look around with TonyPi's head only. Move through left, right, up, down, "
                   "and center absolute positions, capture a fresh camera image at each, "
                   "and return all labeled views for a scene description. Does not turn the body.",
    "parameters": {"type": "object", "properties": {}},
}
TOOLS = [
    {"type": "function", "name": name, "description": description,
     "parameters": {"type": "object", "properties": {}}}
    for name, description in (
        ("connect_tonypi", "Connect TonyPi's control services; this does not "
         "capture a camera frame."),
        ("disconnect_tonypi", "Stop and disconnect TonyPi"),
        ("tonypi_status", "Report only whether TonyPi's control connection is active. "
         "This tool cannot see the camera or describe a scene."),
    )
]
TOOLS.append({
    "type": "function", "name": "capture_tonipy_stream",
    "description": "Capture TonyPi's own camera to answer an open-ended scene question, "
                   "including 'what's in front of you?' when addressing TonyPi. "
                   "Use this when no specific target was named. Return the image to the model.",
    "parameters": {"type": "object", "properties": {}},
})
TOOLS.append({
    "type": "function", "name": "tonypi_visual_step",
    "description": "Make one short TonyPi movement toward a named visible object using the "
                   "fresh TonyPi camera image from the previous tool result. "
                   "Returns a new camera image for the next decision. Use one call at a time; "
                   "do not batch steps or claim a measured stopping distance.",
    "parameters": {"type": "object", "properties": {
        "target": {"type": "string", "description": "Object identified in TonyPi's latest image."},
        "action": {"type": "string", "enum": list(VISUAL_ACTIONS)},
    }, "required": ["target", "action"]},
})
TOOLS.append({
    "type": "function", "name": "tonypi_finish_approach",
    "description": "Finish a TonyPi visual approach using the latest camera frame. "
                   "For very_close, give the target's bounds in 0-1000 image coordinates. "
                   "Only confirm closeness when the target occupies a large part of the image "
                   "and reaches its lower region. Otherwise continue short visual steps or "
                   "finish as blocked, lost, or uncertain.",
    "parameters": {"type": "object", "properties": {
        "status": {"type": "string", "enum": ["very_close", "blocked", "lost", "uncertain"]},
        "target_box": {"type": "object", "properties": {
            key: {"type": "integer", "minimum": 0, "maximum": 1000}
            for key in ("left", "top", "right", "bottom")
        }, "required": ["left", "top", "right", "bottom"]},
    }, "required": ["status"]},
})
TOOLS.append({
    "type": "function", "name": "robot_action",
    "description": "Perform one requested preset TonyPi action such as stand or wave. "
                   "For image-guided approach to an object, use tonypi_visual_step instead.",
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": list(ACTION_NAMES),
                   "description": "Use forward_step for one counted forward step."}},
        "required": ["action"]},
})


class TonyPiSkill:
    identifier = "tonypi"
    target_aliases = ("tonypi", "tony pi", "tony pie")
    vision_tools = frozenset({"robot_action"})
    vision_phrases = frozenset({
        "wave", "move forward", "go forward", "move backward", "go backward",
        "turn left", "turn right",
    })
    visual_description = (
        "TonyPi is a humanoid: an upright white robot "
        "standing on two legs, with two articulated arms and open claw-like hands. "
        "It has a boxy white chest with a black pulse waveform, a small head with "
        "one round camera lens, black rectangular joint servos, and broad flat "
        "silver feet. Its upright two-arm, two-leg layout is the strongest cue. "
        "Exposed servos or a camera alone do not distinguish it from RoSPug."
    )

    def __init__(
        self, host: str, *, dry_run: bool = False, password: str | None = None,
        head_hand_port: int = 8084,
        upper_body: TonyPiUpperBody | None = None,
        target_settings: TargetSettings | None = None,
    ):
        self.tools = TonyPiTools(
            host, dry_run=dry_run, password=password, head_hand_port=head_hand_port,
        )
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
            *TOOLS, *((SCAN_TOOL, *MCP_TOOLS) if upper_body else ()),
            *(TARGET_TOOLS if target_settings else ()),
        ]
        camera_url = f"http://{host}:8081/stream"
        self.camera_url = camera_url
        self.last_visual_frame_at: float | None = None
        self.visual_steps = 0
        self.visual_finished = False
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
        if self.upper_body is not None:
            instructions += (
                f"\n{arm_motor_reference()}\n"
            )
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
            if self.navigator is not None:
                self.navigator.calibrated_widths.clear()
            if self.upper_body is not None:
                self.upper_body.close()

    def begin_workflow(self) -> None:
        self.last_visual_frame_at = None
        self.visual_steps = 0
        self.visual_finished = False

    @property
    def needs_visual_completion(self) -> bool:
        return self.visual_steps > 0 and not self.visual_finished

    def start(self) -> str:
        return self.execute("connect_tonypi", {})

    def execute(self, name: str, arguments: dict) -> str | ToolImageResult | ToolFramesResult:
        return self.execute_step(name, arguments, Event())

    def emergency_stop(self) -> str:
        return self.tools.robot_action("stand")

    def _capture_camera(self) -> bytes:
        try:
            return snapshot_jpeg(self.camera_url)
        except ObservationError:
            if not self.tools.recover_camera_stream():
                raise
            return snapshot_jpeg(self.camera_url)

    def execute_step(
        self, name: str, arguments: dict, cancel: Event,
    ) -> str | ToolImageResult | ToolFramesResult:
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        if not isinstance(arguments, dict):
            return "That command is not available."
        if name == "capture_tonipy_stream" and not arguments:
            try:
                image = self._capture_camera()
                self.last_visual_frame_at = time.monotonic()
                return ToolImageResult("Fresh TonyPi camera frame.", image)
            except ObservationError:
                return ToolFailure("I couldn't get a fresh TonyPi camera frame.")
        if name == "tonypi_scan_surroundings" and not arguments:
            if self.upper_body is None:
                return ToolFailure("TonyPi's head controls are unavailable.")
            if not self.connected:
                return ToolFailure("Connect to TonyPi before scanning its surroundings.")
            frames = []
            for label, pan, tilt in SCAN_POSES:
                if cancel.is_set():
                    return ToolFailure("TonyPi's surroundings scan was stopped.")
                moved = self.upper_body.execute(
                    "tonypi_set_head", {"pan": pan, "tilt": tilt}, cancel,
                )
                if isinstance(moved, ToolFailure):
                    return moved
                if cancel.wait(SCAN_SETTLE_SECONDS):
                    return ToolFailure("TonyPi's surroundings scan was stopped.")
                try:
                    jpeg = self._capture_camera()
                except ObservationError:
                    return ToolFailure(
                        f"TonyPi's camera failed while scanning the {label} view."
                    )
                frames.append((f"TonyPi {label} view", jpeg))
            self.last_visual_frame_at = time.monotonic()
            return ToolFramesResult(
                "Five fresh TonyPi camera views. Describe what is visible across these "
                "directions; do not claim a full 360-degree view.",
                tuple(frames),
            )
        if name == "tonypi_visual_step" and set(arguments) == {"target", "action"}:
            target, action = arguments["target"], arguments["action"]
            if not isinstance(target, str) or not target.strip() or action not in VISUAL_ACTIONS:
                return ToolFailure("Choose a visible target and one short movement.")
            if self.last_visual_frame_at is None:
                return ToolFailure("Capture TonyPi's camera before a visual movement.")
            if time.monotonic() - self.last_visual_frame_at > 20:
                return ToolFailure("TonyPi's last camera frame is too old. Capture a fresh one.")
            if not self.connected:
                return ToolFailure("Connect to TonyPi before a visual movement.")
            self.visual_steps += 1
            result = self.tools.robot_action(action, cancel=cancel)
            if isinstance(result, ToolFailure):
                return result
            if cancel.is_set():
                return ToolFailure("Workflow stopped.")
            try:
                image = self._capture_camera()
            except ObservationError:
                return ToolFailure("TonyPi stopped, but its camera did not return the next frame.")
            self.last_visual_frame_at = time.monotonic()
            return ToolImageResult(
                f"TonyPi completed one {action} toward {target.strip()} "
                f"({self.visual_steps} short movements so far). Inspect the new image.",
                image,
            )
        if name == "tonypi_finish_approach" and set(arguments) <= {"status", "target_box"}:
            status = arguments.get("status")
            if isinstance(status, str) and status in {"blocked", "lost", "uncertain"}:
                self.visual_finished = True
                return ToolFailure(f"TonyPi stopped because the target is {status} in its camera view.")
            if status != "very_close" or self.last_visual_frame_at is None:
                return ToolFailure("TonyPi needs a fresh camera frame before confirming proximity.")
            if time.monotonic() - self.last_visual_frame_at > 20:
                return ToolFailure("TonyPi's camera frame is too old to confirm proximity.")
            box = arguments.get("target_box")
            if not isinstance(box, dict) or set(box) != {"left", "top", "right", "bottom"}:
                return "Give the visible target bounds from the latest frame, or keep observing."
            if any(type(value) is not int or not 0 <= value <= 1000 for value in box.values()):
                return "The target bounds were invalid; inspect the latest image again."
            left, top, right, bottom = (box[key] for key in ("left", "top", "right", "bottom"))
            width, height = right - left, bottom - top
            if width <= 0 or height <= 0 or bottom < 900 or (width < 750 and height < 800):
                return (
                    "The target does not yet fill enough of the lower camera view to "
                    "confirm visual closeness. Continue only if the path is clear."
                )
            self.visual_finished = True
            return (
                "TonyPi stopped with the target very large in its camera view. "
                "This confirms visual closeness, not a measured distance."
            )
        if self.navigator is not None and name in TARGET_NAMES:
            return self.navigator.execute(name, arguments, cancel)
        if self.upper_body is not None and name in MCP_NAMES:
            offline_preview = name == ARM_MOTION_TOOL and self.upper_body.dry_run
            if not self.connected and not offline_preview:
                return ToolFailure("Connect to TonyPi before moving its head, arm, or grippers.")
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
            "tonypi_status": self.tools.robot_status,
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
        head_hand_port=int(settings.get("TONYPI_HH_PORT", "8084")),
        upper_body=upper_body,
        target_settings=TargetSettings.from_settings(settings),
    )
