#!/usr/bin/env python3
"""MCP server exposing TonyPi head, arm/hand, and body/leg action controls.

Talks to:
  - head-hand_server.py (default http://192.168.1.7:8084)
  - Watchtower-Lite / TonyPi action server (default http://192.168.1.7:8082)

Configure via environment variables:
  TONYPI_IP          Robot IP (default: 192.168.1.7)
  TONYPI_HH_PORT     head-hand_server.py port (default: 8084)
  TONYPI_ACTION_PORT Body action server port (default: 8082)
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Literal

from mcp.server.fastmcp import FastMCP

PI_IP = os.environ.get("TONYPI_IP", "192.168.1.7")
HH_PORT = int(os.environ.get("TONYPI_HH_PORT", "8084"))
ACTION_PORT = int(os.environ.get("TONYPI_ACTION_PORT", "8082"))
PAN_DIRECTION = -1.0

DEFAULT_JOINTS = {
    "left_shoulder_side":  {"id": 7,  "min": 450, "max": 940, "center": 840},
    "left_shoulder_fwd":   {"id": 8,  "min": 350, "max": 850, "center": 750},
    "left_elbow":          {"id": 6,  "min": 400, "max": 700, "center": 570},
    "left_hand":           {"id": 18, "min": 100, "max": 900, "center": 500, "open": 250, "close": 700},
    "right_shoulder_side": {"id": 15, "min": 95,  "max": 580, "center": 175},
    "right_shoulder_fwd":  {"id": 16, "min": 180, "max": 660, "center": 267},
    "right_elbow":         {"id": 14, "min": 350, "max": 650, "center": 485},
    "right_hand":          {"id": 17, "min": 400, "max": 900, "center": 503, "open": 400, "close": 800},
}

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


def _load_joints() -> dict:
    cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "arm_config.json")
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data.get("joints"), dict):
                return data["joints"]
        except Exception:
            pass
    return DEFAULT_JOINTS


JOINTS = _load_joints()
mcp = FastMCP("tonypi-control")


def _hh_url(path: str) -> str:
    return f"http://{PI_IP}:{HH_PORT}{path}"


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
    """Get current TonyPi head pan/tilt and upper-body arm/hand servo states."""
    return _request_json(_hh_url("/status"))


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
    pan: float | None = None,
    tilt: float | None = None,
    d_pan: float = 0.0,
    d_tilt: float = 0.0,
    center: bool = False,
) -> dict:
    """Move TonyPi's head; positive d_pan turns right and positive d_tilt looks up. Absolute targets are raw pulses."""
    payload: dict = {}
    if center:
        payload["center"] = True
    else:
        if pan is not None:
            payload["pan"] = pan
        if tilt is not None:
            payload["tilt"] = tilt
        if d_pan != 0.0:
            payload["d_pan"] = PAN_DIRECTION * d_pan
        if d_tilt != 0.0:
            payload["d_tilt"] = d_tilt
    return _request_json(_hh_url("/head"), payload)


@mcp.tool()
def center_head() -> dict:
    """Center TonyPi's head pan and tilt to neutral."""
    return _request_json(_hh_url("/head"), {"center": True})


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
    """Move TonyPi's arm/hand servos by joint name (clamped to arm_config.json limits).

    Key calibrated ranges:
      left_shoulder_side (ID 7): 450-940, center=840, out=500, in=938
      left_shoulder_fwd  (ID 8): 350-850, center=750, fwd=373
      right_shoulder_side(ID 15): 95-580, center=175, out=510, in=97
      right_shoulder_fwd (ID 16): 180-660, center=267, fwd=630
      right_hand         (ID 17): 400-900, center=503, open=400, close=800
    """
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
    for k, v in fields.items():
        if v is not None:
            payload[k] = v
    if duration_ms is not None:
        payload["duration"] = int(duration_ms)
    return _request_json(_hh_url("/hand"), payload)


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
