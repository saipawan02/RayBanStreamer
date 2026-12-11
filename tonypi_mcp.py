#!/usr/bin/env python3
"""MCP server exposing TonyPi head, arm/hand, and body/leg action controls.

Talks to:
  - head-hand_server.py (default http://192.168.1.7:8084)
  - Watchtower-Lite / TonyPi action server (default http://192.168.1.7:8082)

Configure via environment variables:
  TONYPI_HOST        Robot host (legacy alias: TONYPI_IP; default: 192.168.1.7)
  TONYPI_HEAD_PORT   Head endpoint (defaults to TONYPI_HH_PORT)
  TONYPI_HH_PORT     Head/hand server port (default: 8084)
  TONYPI_ACTION_PORT Body action server port (default: 8082)
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field, StrictInt

from voice_agent.skills.tonypi.actuators import DEFAULT_JOINTS, JOINT_IDS, JOINTS, POSE_KEYS

PI_IP = os.environ.get("TONYPI_HOST") or os.environ.get("TONYPI_IP", "192.168.1.7")
HH_PORT = int(os.environ.get("TONYPI_HH_PORT", "8084"))
HEAD_PORT = int(os.environ.get("TONYPI_HEAD_PORT", str(HH_PORT)))
ACTION_PORT = int(os.environ.get("TONYPI_ACTION_PORT", "8082"))


BODY_ACTIONS = {
    "move": ["go_forward", "back_fast", "left_move_fast", "right_move_fast", "stand"],
    "turn": ["turn_left", "turn_right", "stepping", "stand_slow"],
    "combat": ["left_shot_fast", "right_shot_fast", "left_kick", "right_kick", "left_uppercut", "right_uppercut", "wing_chun"],
    "performance": ["push_ups", "sit_ups", "squat", "wave", "bow", "jugong", "chest", "twist", "weightlifting"],
    "recovery": ["stand_up_front", "stand_up_back"],
}

WALK_MAP = {
    "forward": "go_forward",
    "back": "back_fast",
    "left": "left_move_fast",
    "right": "right_move_fast",
    "turn_left": "turn_left",
    "turn_right": "turn_right",
    "march": "stepping",
    "stop": "stand",
}


mcp = FastMCP("tonypi-control")


ArmPose = Literal["center", "forward", "out", "in", "open", "close", "up"]


class ArmInterpolation(BaseModel):
    start: ArmPose
    end: ArmPose
    fraction: float = Field(ge=0, le=1, strict=True)


class ArmPosition(BaseModel):
    joint: str | None = None
    servo_id: StrictInt | None = None
    target: StrictInt | ArmPose | ArmInterpolation


def _hh_url(path: str) -> str:
    return f"http://{PI_IP}:{HH_PORT}{path}"


def _head_url(path: str) -> str:
    return f"http://{PI_IP}:{HEAD_PORT}{path}"


def _action_url(name: str) -> str:
    return f"http://{PI_IP}:{ACTION_PORT}/action/{urllib.parse.quote(name)}"


def _request_json(url: str, payload: dict | None = None, timeout: float = 5.0) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return {"ok": True, "status": resp.status, "data": json.loads(raw)}
            except json.JSONDecodeError:
                return {"ok": True, "status": resp.status, "data": raw}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return {"ok": False, "status": exc.code, "error": body}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# --- Status & Discovery ---

@mcp.tool()
def get_status() -> dict:
    """Get current head pan and tilt, plus arm/hand status when using the combined service."""
    return _request_json(_head_url("/status"))


@mcp.tool()
def scan_servos(ids: list[int] | None = None, fast: bool = True, rx: bool = False) -> dict:
    """Scan bus servo IDs on TonyPi (only works when TonyPi.py is not holding the serial port)."""
    params = {}
    if ids:
        params["ids"] = ",".join(str(int(x)) for x in ids)
    if fast:
        params["fast"] = "1"
    if rx:
        params["rx"] = "1"
    qs = f"?{urllib.parse.urlencode(params)}" if params else ""
    return _request_json(_hh_url(f"/hand/scan{qs}"), timeout=12.0)


# --- Head Movement (PWM Servos 1 & 2) ---

@mcp.tool()
def move_head(
    pan: StrictInt,
    tilt: StrictInt,
) -> dict:
    """Set TonyPi's head pan and tilt to absolute values from 1000 to 2000."""
    if any(type(value) is not int or not 1000 <= value <= 2000 for value in (pan, tilt)):
        return {"ok": False, "validation_error": "Head values must be integers from 1000 to 2000."}
    return _request_json(_head_url("/head"), {"pan": pan, "tilt": tilt})


@mcp.tool()
def center_head() -> dict:
    """Center TonyPi's head pan and tilt to neutral."""
    return _request_json(_head_url("/head"), {"pan": 1500, "tilt": 1500})


# --- Hand & Arm Movement (Bus Servos) ---

@mcp.tool()
def move_arms(
    left_shoulder_side: float | None = None,
    left_shoulder_fwd: float | None = None,
    right_shoulder_side: float | None = None,
    right_shoulder_fwd: float | None = None,
    right_hand: float | None = None,
    left_elbow: float | None = None,
    right_elbow: float | None = None,
    left_hand: float | None = None,
    duration_ms: int | None = None,
    center: bool = False,
) -> dict:
    """Send arm/hand targets by joint name. The robot's hand server applies its limits."""
    payload: dict = {}
    if center:
        payload["center"] = True
    fields = {
        "left_shoulder_side": left_shoulder_side,
        "left_shoulder_fwd": left_shoulder_fwd,
        "right_shoulder_side": right_shoulder_side,
        "right_shoulder_fwd": right_shoulder_fwd,
        "right_hand": right_hand,
        "left_elbow": left_elbow,
        "right_elbow": right_elbow,
        "left_hand": left_hand,
    }
    for joint, pulse in fields.items():
        if pulse is None:
            continue
        default = DEFAULT_JOINTS[joint]
        config = JOINTS.get(joint, default)
        if "_shoulder_" in joint or config["id"] != default["id"]:
            # The Pi service calls these joints pitch/roll. Servo IDs match its wire protocol.
            payload.setdefault("servos", {})[str(config["id"])] = pulse
        else:
            payload[joint] = pulse
    if duration_ms is not None:
        payload["duration"] = int(duration_ms)
    return _request_json(_hh_url("/hand"), payload)


@mcp.tool()
def position_arms(positions: list[ArmPosition]) -> dict:
    """Move calibrated arm or gripper servos by joint name or bus ID."""
    if not positions:
        return {"ok": False, "validation_error": "Choose at least one arm joint."}
    targets: dict[str, int | float] = {}
    ids: dict[str, int] = {}
    for position in positions:
        joint, requested = position.joint, position.target
        if (joint is None) == (position.servo_id is None):
            return {
                "ok": False, "validation_error": "Specify either a joint name or a servo ID for each target.",
            }
        if position.servo_id is not None:
            matches = [name for name, servo_id in JOINT_IDS.items() if servo_id == position.servo_id]
            if len(matches) != 1:
                return {
                    "ok": False, "validation_error": f"No unique calibrated arm joint for servo {position.servo_id}.",
                }
            joint = matches[0]
        if joint not in DEFAULT_JOINTS or joint in targets:
            return {"ok": False, "validation_error": f"Choose a supported joint once per move: {joint}."}
        config = JOINTS.get(joint, DEFAULT_JOINTS[joint])
        if isinstance(requested, ArmInterpolation):
            start = config.get(POSE_KEYS[requested.start])
            end = config.get(POSE_KEYS[requested.end])
            if (start is None or end is None or not config["min"] <= start <= config["max"]
                    or not config["min"] <= end <= config["max"]):
                return {"ok": False, "validation_error": f"{joint} needs two calibrated interpolation endpoints."}
            pulse = round(start + (end - start) * requested.fraction)
        else:
            pulse = config.get(POSE_KEYS[requested]) if isinstance(requested, str) else requested
        if pulse is None:
            return {"ok": False, "validation_error": f"{joint} has no calibrated {requested} pose."}
        if not config["min"] <= pulse <= config["max"]:
            return {"ok": False, "validation_error": (
                f"{joint} requires a pulse from {config['min']} to {config['max']}."
            )}
        targets[joint] = pulse
        ids[joint] = config["id"]

    result = move_arms(**targets, duration_ms=1000)
    if result.get("ok") is not True:
        return result
    state = result.get("data")
    joints = state.get("joints") if isinstance(state, dict) else None
    if not isinstance(joints, dict):
        return {"ok": False, "validation_error": "TonyPi did not report the resulting arm targets."}
    reported = {entry.get("id"): entry for entry in joints.values() if isinstance(entry, dict)}
    pulses = {}
    for joint, servo_id in ids.items():
        entry = reported.get(servo_id, {})
        requested = targets[joint]
        expected = min(entry.get("max", requested), max(entry.get("min", requested), requested))
        if entry.get("target") != expected:
            return {"ok": False, "validation_error": f"TonyPi did not confirm the target for {joint}."}
        pulses[joint] = expected
    return {**result, "pulses": pulses}


@mcp.tool()
def move_servos(servos: dict[str, float], duration_ms: int | None = None) -> dict:
    """Move arbitrary bus servos by ID map, e.g. {'7': 500, '15': 510}."""
    payload: dict = {"servos": servos}
    if duration_ms is not None:
        payload["duration"] = int(duration_ms)
    return _request_json(_hh_url("/hand"), payload)


@mcp.tool()
def nudge_servos(deltas: dict[str, float], duration_ms: int | None = None) -> dict:
    """Apply relative pulse deltas by servo ID or joint name, e.g. {'7': -50}."""
    payload: dict = {"deltas": deltas}
    if duration_ms is not None:
        payload["duration"] = int(duration_ms)
    return _request_json(_hh_url("/hand"), payload)


@mcp.tool()
def center_arms(duration_ms: int = 500) -> dict:
    """Move all upper-body arm/hand servos smoothly back to their rest center."""
    return _request_json(_hh_url("/hand"), {"center": True, "duration": int(duration_ms)})


@mcp.tool()
def set_gripper(
    hand: Literal["right", "left"] = "right",
    state: Literal["open", "close", "pulse"] = "open",
    pulse: float | None = None,
    duration_ms: int = 300,
) -> dict:
    """Open, close, or set a specific pulse on TonyPi's hand gripper."""
    key = f"{hand}_hand"
    cfg = JOINTS.get(key, DEFAULT_JOINTS[key])
    if state == "open":
        target = cfg.get("open", cfg["min"])
    elif state == "close":
        target = cfg.get("close", cfg["max"])
    else:
        target = pulse if pulse is not None else cfg["center"]
    return _request_json(_hh_url("/hand"), {key: target, "duration": int(duration_ms)})


@mcp.tool()
def arm_preset(action: Literal["center", "open_hands", "close_hands", "wave_left", "wave_right"]) -> dict:
    """Run a built-in upper-body arm/hand preset on head-hand_server.py."""
    return _request_json(_hh_url("/hand"), {"action": action})


@mcp.tool()
def set_arm_torque(enable: bool, ids: list[int] | None = None) -> dict:
    """Enable or release holding torque on bus servos (defaults to arm IDs 6,7,8,14,15,16)."""
    target_ids = ids if ids is not None else [6, 7, 8, 14, 15, 16]
    return _request_json(_hh_url("/hand"), {"torque": bool(enable), "ids": target_ids})


# --- Body & Leg Actions (Watchtower-Lite :8082 & Custom .d6a) ---

@mcp.tool()
def list_body_actions() -> dict:
    """List built-in Watchtower-Lite body/leg actions (custom .d6a filenames also work with run_body_action)."""
    return {"action_port": ACTION_PORT, "actions": BODY_ACTIONS}


@mcp.tool()
def run_body_action(action_name: str) -> dict:
    """Execute any Watchtower-Lite or custom .d6a action group (filename without .d6a) on port 8082."""
    return _request_json(_action_url(action_name), timeout=8.0)


@mcp.tool()
def walk(
    direction: Literal["forward", "back", "left", "right", "turn_left", "turn_right", "march", "stop"],
) -> dict:
    """Walk or turn TonyPi using Watchtower-Lite gait actions."""
    action_name = WALK_MAP[direction]
    return _request_json(_action_url(action_name), timeout=8.0)


if __name__ == "__main__":
    mcp.run()
