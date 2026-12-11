"""TonyPi arm calibration shared by the MCP server and voice prompt."""

import json
from pathlib import Path


# The up targets use only the arm channels from the raised catch_ball_up pose.
DEFAULT_JOINTS = {
    "left_shoulder_side": {
        "id": 7, "min": 450, "max": 940, "center": 840, "out": 500, "in": 938, "up": 900,
    },
    "left_shoulder_fwd": {"id": 8, "min": 350, "max": 850, "center": 750, "fwd": 373, "up": 400},
    "left_elbow": {"id": 6, "min": 320, "max": 700, "center": 570, "up": 550},
    "left_hand": {"id": 18, "min": 100, "max": 900, "center": 500, "open": 250, "close": 700},
    "right_shoulder_side": {
        "id": 15, "min": 95, "max": 580, "center": 175, "out": 510, "in": 97, "up": 100,
    },
    "right_shoulder_fwd": {"id": 16, "min": 180, "max": 660, "center": 267, "fwd": 630, "up": 600},
    "right_elbow": {"id": 14, "min": 350, "max": 650, "center": 485, "up": 450},
    "right_hand": {"id": 17, "min": 400, "max": 900, "center": 503, "open": 400, "close": 800},
}

JOINT_ROLES = {
    "shoulder_side": "moves the arm away from or toward the side of the torso",
    "shoulder_fwd": "raises or lowers the arm in front of the torso",
    "elbow": "bends or extends the forearm",
    "hand": "opens or closes the gripper",
}

POSE_KEYS = {
    "center": "center", "forward": "fwd", "out": "out", "in": "in",
    "open": "open", "close": "close", "up": "up",
}


def _load_joints() -> dict[str, dict[str, int]]:
    path = Path(__file__).resolve().parents[3] / "arm_config.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_JOINTS
    if isinstance(data, dict) and isinstance(data.get("joints"), dict):
        return data["joints"]
    return DEFAULT_JOINTS


JOINTS = _load_joints()
JOINT_IDS = {joint: JOINTS.get(joint, default)["id"] for joint, default in DEFAULT_JOINTS.items()}


def arm_motor_reference() -> str:
    lines = [
        "Arm and gripper calibration",
        "The ranges are MCP pulse limits. The Pi may impose tighter limits.",
        "Joint | Servo ID | Function | Pulse range | Named targets",
        "--- | --- | --- | --- | ---",
    ]
    for joint, default in DEFAULT_JOINTS.items():
        config = JOINTS.get(joint, default)
        role = JOINT_ROLES[joint.split("_", 1)[1]]
        poses = ", ".join(
            f"{pose}={config[key]}" for pose, key in POSE_KEYS.items()
            if key in config and config["min"] <= config[key] <= config["max"]
        )
        lines.append(
            f"{joint} | {config['id']} | {role} | {config['min']}–{config['max']} | {poses}"
        )
    return "\n".join(lines)
