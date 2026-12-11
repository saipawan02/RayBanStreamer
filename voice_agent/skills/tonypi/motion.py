"""Compile Gemini's symbolic arm plans into bounded, timed servo frames."""

MOTOR_NAMES = {
    6: "left_elbow",
    7: "left_shoulder_side",
    8: "left_shoulder_fwd",
    14: "right_elbow",
    15: "right_shoulder_side",
    16: "right_shoulder_fwd",
    17: "right_hand",
    18: "left_hand",
}
MOTOR_LIMITS = {motor_id: (0, 1000) for motor_id in MOTOR_NAMES}

# These are the user's measured poses. Keep them as data so new actions can be
# composed without adding one Python function per spoken phrase.
POSES = {
    "t_pose": {6: 500, 7: 500, 8: 300, 14: 500, 15: 500, 16: 700, 17: 650, 18: 500},
    "hands_forward": {6: 500, 7: 1000, 8: 300, 14: 500, 15: 0, 16: 700, 17: 650, 18: 500},
    "t_pose_palms_down": {6: 570, 7: 500, 8: 750, 14: 500, 15: 500, 16: 267, 17: 650, 18: 500},
    "rest": {6: 570, 7: 840, 8: 750, 14: 485, 15: 175, 16: 267, 17: 503, 18: 500},
    "t_pose_palms_up": {6: 500, 7: 500, 8: 0, 14: 500, 15: 500, 16: 1000, 17: 650, 18: 500},
    "hands_up": {6: 500, 7: 989, 8: 0, 14: 500, 15: 0, 16: 1000, 17: 449, 18: 500},
}

SIDES = ("left", "right", "both")
ELBOWS = {"left": 6, "right": 14}
STEP_FIELDS = {
    "move_to_pose": {"pose", "side"},
    "oscillate": {"side", "offset", "cycles"},
    "pause": set(),
}

TOOL_NAME = "tonypi_arm_motion"
TOOL_SCHEMA = {
    "type": "function",
    "name": TOOL_NAME,
    "description": "Execute a sequence of measured arm poses, elbow oscillations, or pauses.",
    "parameters": {
        "type": "object",
        "properties": {
            "steps": {
                "type": "array", "minItems": 1, "maxItems": 8,
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "enum": list(STEP_FIELDS)},
                        "side": {"type": "string", "enum": list(SIDES)},
                        "pose": {"type": "string", "enum": list(POSES)},
                        "duration_ms": {"type": "integer", "minimum": 100, "maximum": 5000},
                        "offset": {"type": "integer", "minimum": 1, "maximum": 25},
                        "cycles": {"type": "integer", "minimum": 1, "maximum": 4},
                    },
                    "required": ["type", "duration_ms"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["steps"],
        "additionalProperties": False,
    },
}


def _integer(value: object, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def compile_plan(plan: dict) -> list[tuple[dict[int, int], int]]:
    """Resolve and validate every frame before any hardware request."""
    steps = plan.get("steps")
    if set(plan) != {"steps"} or not isinstance(steps, list) or not 1 <= len(steps) <= 8:
        raise ValueError("Provide 1 to 8 motion steps.")
    frames = []
    targets = {}
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("Each motion step must be an object.")
        kind = step.get("type")
        if not isinstance(kind, str) or kind not in STEP_FIELDS:
            raise ValueError("Unsupported arm motion step.")
        if set(step) != STEP_FIELDS[kind] | {"type", "duration_ms"}:
            raise ValueError(f"Invalid fields for {kind}.")
        duration = step["duration_ms"]
        minimum = {"move_to_pose": 1500, "oscillate": 350, "pause": 100}[kind]
        if not _integer(duration, minimum, 5000):
            raise ValueError(f"{kind} duration must be {minimum}–5000 ms.")
        if kind == "pause":
            frames.append(({}, duration))
            continue
        side = step["side"]
        if side not in SIDES:
            raise ValueError("Choose left, right, or both.")
        if kind == "move_to_pose":
            pose = step["pose"]
            if not isinstance(pose, str) or pose not in POSES:
                raise ValueError("Unknown measured arm pose.")
            pulses = {
                motor: pulse for motor, pulse in POSES[pose].items()
                if not MOTOR_NAMES[motor].endswith("_hand")
                and (side == "both" or MOTOR_NAMES[motor].startswith(side + "_"))
            }
            targets.update(pulses)
            frames.append((pulses, duration))
            continue
        offset, cycles = step["offset"], step["cycles"]
        if side not in ELBOWS or not _integer(offset, 1, 25) or not _integer(cycles, 1, 4):
            raise ValueError("Oscillation needs one arm, 1–25 pulses, and 1–4 cycles.")
        elbow = ELBOWS[side]
        if elbow not in targets:
            raise ValueError("Set a measured pose on that arm before oscillating.")
        center = targets[elbow]
        for _ in range(cycles):
            frames.extend([({elbow: center - offset}, duration),
                           ({elbow: center + offset}, duration)])
        frames.append(({elbow: center}, duration))
    if not any(pulses for pulses, _ in frames) or sum(ms for _, ms in frames) > 30000:
        raise ValueError("A plan needs arm movement and must fit within 30 seconds.")
    for pulses, _ in frames:
        for motor, pulse in pulses.items():
            if not _integer(pulse, *MOTOR_LIMITS[motor]):
                raise ValueError(f"Servo {motor} exceeds its tested pulse range.")
    return frames

