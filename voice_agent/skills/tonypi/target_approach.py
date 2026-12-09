"""Observe visible targets and approach them with the same bounded controller."""

from __future__ import annotations

import json
import math
import os
import subprocess
import time
from dataclasses import dataclass
from threading import Event
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    import numpy as np

from workflow import ToolFailure

from .tools import TonyPiTools
from .upper_body import TonyPiUpperBody

FRAME_WIDTH = 320
MAX_MOVES = 6
PULSE_SECONDS = 0.35
CENTER_TOLERANCE = 0.16
HUES = {
    "red": ((0, 9), (170, 179)),
    "orange": ((10, 22),),
    "yellow": ((23, 38),),
    "green": ((39, 85),),
    "blue": ((95, 130),),
}
SHAPES = ("round", "rectangular")
TOOL_NAMES = {"tonypi_find_target", "tonypi_approach_target"}
TOOL_SCHEMAS = [
    {
        "type": "function", "name": name, "description": description,
        "parameters": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Exact configured target name."},
                "color": {"type": "string", "enum": sorted(HUES)},
                "shape": {"type": "string", "enum": list(SHAPES)},
            },
        },
    }
    for name, description in (
        ("tonypi_find_target", "Locate a target in TonyPi's camera without moving. "
         "Use a configured target name or describe its color and shape."),
        ("tonypi_approach_target", "Approach a visible target at a calibrated gap. "
         "Use a configured target name or describe its color and shape."),
    )
]
PHRASES = ("find the red ball", "go to the red ball", "stand next to the red ball",
           "find the blue box", "go to the blue box", "approach the target")


@dataclass(frozen=True)
class Target:
    name: str
    color: str
    shape: str
    stop_width: int | None = None


@dataclass(frozen=True)
class TargetSettings:
    profiles: tuple[Target, ...] = ()
    default_color: str = "red"

    @classmethod
    def from_settings(cls, settings: dict[str, str]) -> TargetSettings:
        color = settings.get(
            "TONYPI_TARGET_COLOR", settings.get("TONYPI_BALL_COLOR", "red"),
        ).strip().lower()
        if color not in HUES:
            raise ValueError("TONYPI_TARGET_COLOR must be red, orange, yellow, green, or blue.")
        try:
            document = json.loads(settings.get("TONYPI_TARGETS", "{}"))
        except ValueError as error:
            raise ValueError("TONYPI_TARGETS must be a JSON object of named targets.") from error
        if not isinstance(document, dict):
            raise ValueError("TONYPI_TARGETS must be a JSON object of named targets.")
        profiles = {}
        for raw_name, fields in document.items():
            name = raw_name.strip()
            if not name or name.casefold() in profiles or not isinstance(fields, dict):
                raise ValueError("TONYPI_TARGETS must use unique names and target objects.")
            hue, shape, stop = (fields.get(key) for key in ("color", "shape", "stop_width_px"))
            if (not isinstance(hue, str) or hue not in HUES or shape not in SHAPES
                    or (stop is not None and (type(stop) is not int or not 24 <= stop <= 160))):
                raise ValueError(f"Invalid color, shape, or stop_width_px for TonyPi target {name!r}.")
            profiles[name.casefold()] = Target(name, hue, shape, stop)

        # Preserve an existing calibration as a regular round-object profile.
        legacy_color = settings.get("TONYPI_BALL_COLOR", "red").strip().lower()
        legacy_name = f"{legacy_color} ball"
        legacy_width = settings.get("TONYPI_BALL_STOP_WIDTH_PX", "").strip()
        if legacy_width and legacy_name not in profiles:
            if legacy_color not in HUES or not legacy_width.isdecimal() or not 24 <= int(legacy_width) <= 160:
                raise ValueError("The legacy ball calibration needs a supported color and width of 24–160.")
            profiles[legacy_name] = Target(legacy_name, legacy_color, "round", int(legacy_width))
        return cls(tuple(profiles.values()), color)

    def resolve(self, arguments: dict) -> Target:
        if "target" in arguments:
            name = arguments["target"]
            if set(arguments) == {"target"} and isinstance(name, str):
                for profile in self.profiles:
                    if profile.name.casefold() == name.strip().casefold():
                        return profile
            raise ObservationError("Choose one configured target by name, or specify its color and shape.")
        color, shape = arguments.get("color", self.default_color), arguments.get("shape")
        if (set(arguments) - {"color", "shape"} or not isinstance(color, str)
                or color not in HUES or shape not in SHAPES):
            raise ObservationError("Choose a supported target color and shape.")
        matches = [p for p in self.profiles if (p.color, p.shape) == (color, shape)]
        if len(matches) > 1:
            raise ObservationError("More than one configured target matches. Which one do you mean?")
        return matches[0] if matches else Target(f"{color} {shape} target", color, shape)


@dataclass(frozen=True)
class Observation:
    offset: float
    width: float


class ObservationError(RuntimeError):
    """An observation cannot be used to make a movement decision."""


def detect_target(image: np.ndarray, target: Target) -> Observation:
    """Find exactly one matching silhouette, with width in 320-pixel coordinates."""
    import cv2
    import numpy as np

    height, width = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = np.zeros((height, width), dtype=np.uint8)
    for low, high in HUES[target.color]:
        mask |= cv2.inRange(hsv, (low, 95, 65), (high, 255, 255))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    matches = []
    for contour in contours:
        area = cv2.contourArea(contour)
        perimeter = cv2.arcLength(contour, True)
        if area < 85 or not perimeter:
            continue
        left, top, box_width, box_height = cv2.boundingRect(contour)
        if left < 2 or top < 2 or left + box_width > width - 2 or top + box_height > height - 2:
            continue
        if target.shape == "round":
            (x, _), radius = cv2.minEnclosingCircle(contour)
            if 4 * math.pi * area / perimeter**2 < 0.72 or area < 0.72 * math.pi * radius**2:
                continue
            apparent_width = 2 * radius
        else:
            polygon = cv2.approxPolyDP(contour, 0.025 * perimeter, True)
            if len(polygon) != 4 or not cv2.isContourConvex(polygon):
                continue
            rectangle = cv2.minAreaRect(contour)
            rect_width, rect_height = rectangle[1]
            if area < 0.80 * rect_width * rect_height or min(rect_width, rect_height) < 8:
                continue
            x, apparent_width = rectangle[0][0], box_width
        matches.append(Observation(2 * x / width - 1, apparent_width * FRAME_WIDTH / width))
    if len(matches) != 1:
        message = "I don't see a clear" if not matches else "I see more than one"
        raise ObservationError(f"{message} match for {target.name} in TonyPi's camera.")
    return matches[0]


def snapshot(url: str) -> np.ndarray:
    """Open a short-lived reader to avoid acting on an old buffered frame."""
    import cv2
    import numpy as np

    try:
        result = subprocess.run(
            [os.environ.get("FFMPEG_PATH", "ffmpeg"), "-hide_banner", "-loglevel", "error",
             "-nostdin", "-rw_timeout", "2000000", "-i", url, "-frames:v", "1",
             "-vf", f"scale={FRAME_WIDTH}:-2", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"],
            capture_output=True, timeout=4, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ObservationError("TonyPi's camera did not return a fresh frame.") from error
    if result.returncode or not result.stdout:
        raise ObservationError("TonyPi's camera did not return a fresh frame.")
    image = cv2.imdecode(np.frombuffer(result.stdout, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ObservationError("I couldn't decode TonyPi's camera frame.")
    return image


class TargetNavigator:
    def __init__(
        self, settings: TargetSettings, robot: TonyPiTools, upper_body: TonyPiUpperBody | None,
        capture: Callable[[], np.ndarray],
        detect: Callable[[np.ndarray, Target], Observation] = detect_target,
    ):
        self.settings = settings
        self.robot = robot
        self.upper_body = upper_body
        self.capture = capture
        self.detect = detect

    def execute(self, name: str, arguments: dict, cancel: Event) -> str:
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        try:
            target = self.settings.resolve(arguments)
            if name == "tonypi_find_target":
                if self.robot.dry_run:
                    return f"Dry run: would look for {target.name} in TonyPi's camera."
                observed = self.detect(self.capture(), target)
                side = "near the center" if abs(observed.offset) <= CENTER_TOLERANCE else (
                    "on the left" if observed.offset < 0 else "on the right"
                )
                return f"I see {target.name} {side}, with a width of {round(observed.width)} pixels."
            if name == "tonypi_approach_target":
                return self._approach(target, cancel)
            return ToolFailure("That target operation is unavailable.")
        except ObservationError as error:
            return ToolFailure(str(error))

    def _approach(self, target: Target, cancel: Event) -> str:
        if not self.robot.connected:
            return ToolFailure("Connect to TonyPi before asking it to approach a target.")
        if self.robot.dry_run:
            return f"Dry run: would use TonyPi's camera to approach {target.name} and stop."
        stop_width = target.stop_width
        if stop_width is None:
            return ToolFailure(f"Measure {target.name} at the desired gap and add its stop width to TONYPI_TARGETS.")
        if self.upper_body is None:
            return ToolFailure("I need TonyPi's head controls to align its camera before moving.")
        result = self.robot.robot_action("stand", cancel=cancel)
        if isinstance(result, ToolFailure):
            return result
        result = self.upper_body.execute("tonypi_look", {"direction": "center"}, cancel)
        if isinstance(result, ToolFailure):
            return result
        if cancel.wait(0.45):
            return ToolFailure("Workflow stopped.")

        deadline = time.monotonic() + 35
        previous_image = None
        previous_observation = None
        previous_action = None
        stalled = 0
        for step in range(MAX_MOVES + 1):
            if cancel.is_set() or time.monotonic() >= deadline:
                return ToolFailure("The approach was interrupted before arrival.")
            image = self.capture()
            if (previous_image is not None and image.shape == previous_image.shape
                    and (image == previous_image).all()):
                return ToolFailure("TonyPi's camera view didn't change after moving. I stopped.")
            observed = self.detect(image, target)
            if observed.width >= stop_width:
                if abs(observed.offset) > CENTER_TOLERANCE:
                    return ToolFailure("The target is already close and off center. I stopped.")
                if cancel.wait(0.2):
                    return ToolFailure("Workflow stopped.")
                confirmed = self.detect(self.capture(), target)
                if cancel.is_set():
                    return ToolFailure("Workflow stopped.")
                if confirmed.width >= stop_width and abs(confirmed.offset) <= CENTER_TOLERANCE:
                    return f"TonyPi is stopped near {target.name} at the calibrated gap."
                return ToolFailure("TonyPi stopped, but the camera could not confirm arrival.")
            if previous_observation is not None:
                progress = (
                    observed.width > previous_observation.width * 1.03 if previous_action == "forward"
                    else abs(observed.offset) < abs(previous_observation.offset) - 0.04
                )
                stalled = 0 if progress else stalled + 1
                if stalled >= 2:
                    return ToolFailure("TonyPi wasn't making visual progress toward the target, so I stopped.")
            if step == MAX_MOVES or time.monotonic() + 7 > deadline:
                break
            if cancel.is_set():
                return ToolFailure("Workflow stopped.")
            action = "forward"
            if abs(observed.offset) > CENTER_TOLERANCE:
                action = "turn_left" if observed.offset < 0 else "turn_right"
            print(f"TonyPi approach step {step + 1}: {action}, target width {observed.width:.0f} px", flush=True)
            result = self.robot.robot_action(action, cancel=cancel, pulse_seconds=PULSE_SECONDS)
            if isinstance(result, ToolFailure):
                return result
            if cancel.wait(0.2):
                return ToolFailure("Workflow stopped.")
            previous_image, previous_observation, previous_action = image, observed, action
        return ToolFailure("TonyPi stopped at the approach limit before it could confirm arrival.")
