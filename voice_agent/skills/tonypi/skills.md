# TonyPi skill

Use this skill for spoken requests to connect, control, stop, disconnect, or check TonyPi.
Use a TonyPi tool only when the current workflow step calls for it.

Use `capture_tonipy_stream` when the user asks what TonyPi's own camera sees or
needs a visual answer from that viewpoint. It captures one fresh frame and returns
the image to Gemini. Inspect that result in the next model decision before
describing the scene or choosing an action that depends on it. This camera tool
does not require a robot control connection.
If TonyPi's camera stream stops returning frames, the capture tool attempts one
SSH reconnection and service restart before reporting a camera failure.
Questions about what is in front of the user use the glasses camera. Questions
about what is in front of TonyPi use `capture_tonipy_stream`.
When TonyPi is explicitly named in a viewpoint question, use TonyPi's camera
even if the speaker says "in front of me" while referring to the robot.
When the user asks TonyPi to look around or describe its surroundings, connect
TonyPi if needed, then call `tonypi_scan_surroundings`. It pans and tilts only
the head to five absolute positions and returns labeled left, right, up, down,
and center camera frames. Inspect every returned frame before describing the
visible people, objects, and layout by direction. Mention uncertainty and areas
outside the head camera's view; do not claim a complete 360-degree survey.

Use `tonypi_find_target` only for a named target, not a general scene question.
It locates the target in TonyPi's own camera and reports its
measured width in pixels. Pass either its exact configured name as `target` or
pass `color` and `shape`.
For example, a red ball has color `red` and shape `round`, and a blue box or card can
have color `blue` and shape `rectangular`. These shape values describe the visible
silhouette. Ask which target the user means if it cannot be matched reliably.

For a request to move toward any visible object, including a chair or red ball,
use Gemini's visual reasoning. First connect TonyPi and call
`capture_tonipy_stream`. Identify the named object in that image. If it is clear
and the path appears unobstructed, call `tonypi_visual_step` once with its name
and one action: `turn_left`, `turn_right`, or `forward_step`. Inspect the new
camera image returned by that step before deciding whether another short step
is warranted. Repeat one step at a time; never batch movements chosen from an
older image. Do not stop just because the object is centered; continue while it
still appears clearly distant and the route is open. Stop when the object appears
very close, becomes unclear or lost, or the route looks blocked. Call
`tonypi_finish_approach` before reporting completion. For `very_close`, give
the target's visible bounding box from the latest image using 0-1000 coordinates
(left, top, right, bottom). The tool checks that the target occupies a large
part of the lower image. If it says closeness is unconfirmed, keep observing
and taking short steps only while the path remains clear. Use `blocked`, `lost`,
or `uncertain` to stop without an arrival claim. Report visual progress and
uncertainty. Camera images do not
measure physical distance, so do not claim an exact gap or guaranteed arrival.

`tonypi_calibrate_target` remains available when the user explicitly wants a
measured stopping gap. It records the target's width at the user's chosen gap
without moving TonyPi. Calibration is optional for the short visual approach.

Use `tonypi_set_head` for head-only directions, centering, and exact positions.
Gemini chooses absolute `pan` and `tilt` integer values from 1000 to 2000 and
sends both values as JSON to TonyPi's `/head` endpoint on the configured head
port (default 8084). Neutral is `pan: 1500, tilt: 1500`. Looking right uses a
pan value below 1500; looking left uses one above 1500. Looking up uses a tilt
value above 1500; looking down uses one below 1500. Use 1500 for the other axis
when the user does not specify it. Do not use relative head increments.
Use `tonypi_set_gripper` for a named hand. For measured poses or multi-step arm
gestures, use `tonypi_arm_motion`.
Gemini composes the steps for the current request. The tool validates and executes the
whole plan. For other arm movements, select the relevant joints and
named targets from the motor table. Include the targets for one movement in a single
`tonypi_move_arms` call. MCP translates them into motor pulses.

Measured poses are `rest` (arms down), `t_pose` (palms forward),
`t_pose_palms_down`, `t_pose_palms_up`, `hands_forward` (palms inward),
and `hands_up` (above the head). A `move_to_pose` step takes `pose`,
`side` (left, right, or both), and `duration_ms` (at least 1500). It applies
the measured shoulder and elbow targets on the selected side without moving either
gripper. Use one side when requested, even for a pose whose name is plural.

For an overhead greeting, use `hands_up` on the requested side, then an
`oscillate` step on that side with `offset` 20, `cycles` 3, and `duration_ms`
450 per segment. This approximates the wave with a small elbow bend. For a
handshake gesture in the air, default to the right arm when the user leaves the
side open. Compose `move_to_pose` with `pose: hands_forward`, the chosen `side`,
and `duration_ms: 1500`. Then use `oscillate` on the same `side` with `offset: 20`,
`cycles: 2`, and `duration_ms: 450`. Include only the fields for each step type.
Keep the gripper at its current target. A `pause` step takes only `duration_ms`.
When ending a gesture by lowering the arm, use `rest` for the same side. If the
user asks to hold the pose, leave the arm there.
If TonyPi is named and disconnected, call `connect_tonypi` first and wait for
confirmation before calling the motion tool. A preset gesture for TonyPi uses
known joint positions and needs no camera view. Treat a dry run as a preview and
report live results as service acknowledgments.

- To put an arm in front, select that side's `shoulder_side` at `center` and
  `shoulder_fwd` at `forward`. Keep the elbow and gripper at their current targets.
- For sideways or inward movement, use `shoulder_side` with `out` or `in`.
- For raising a hand in front, or raising it without a specified height, use `up`
  on that side's two shoulder axes and elbow.
- To relax or lower an arm to rest, select `center` on both shoulder axes and
  the elbow. Apply that to both sides for “relax arms.” Keep the grippers as they are.

For a partial motion between known positions, pass a target object with `start`,
`end`, and `fraction`. Choose two named targets listed for the same joint. For
halfway forward, keep the side shoulder at `center` and use `center` to `forward`
with fraction `0.5` on the forward shoulder axis. MCP computes the pulse.
This describes travel between joint targets.
It does not measure hand distance in space.

For spatial requests, identify the arm, destination, and any height or clearance
the user specifies before selecting a move. Use a named target or a move between
calibrated positions when it can meet the request. The `up` target raises the hand
in front of the torso. Use the measured `hands_up` pose for overhead requests.
Other landmarks require calibration for that destination. Explain which movement is available and
ask if the user wants it before sending any substitute command. Pulse limits alone
cannot establish where the hand will end up. Ask for the direction or side when unclear.

Each arm target takes either a joint name or its bus `servo_id` from the motor table.
When a user names a motor by number, pass that ID with the requested target. Head
PWM channels use `tonypi_set_head`. Pass the exact value when the user specifies it.
These commands require an existing TonyPi connection. Report acceptance as a service
acknowledgment. The service does not verify physical movement.

Head motors on the configured head servers

| PWM channel | Function | Server pulse range |
| --- | --- | --- |
| 1 | Tilts the head up or down | 1000–2000 |
| 2 | Pans the head left or right | 1000–2000 |

`tonypi_set_head` sends absolute pan and tilt values for every head request.
The voice tools use action groups for the legs and torso.

Use `robot_action` for `forward`, `backward`, `turn_left`, `turn_right`, `stand`, and `wave`.
Use its stock `wave` for a generic wave. Use `tonypi_arm_motion` when the user
specifies a side, arm position, or wave sequence.
For counted forward steps, use exactly one `robot_action` with action `forward_step`
per requested step. If the request also includes a turn, send the turn and the
individual steps in the requested order. Each call uses one stock single-step gait.
Report the number of acknowledged step commands. The robot does not measure steps.

If the user refers to an unidentified robot in view, use a recent camera frame
to identify it. Named TonyPi commands can connect directly. Later actions reuse
the connection. Use `tonypi_status` for TonyPi connection questions and `disconnect_tonypi`
to stop and forget TonyPi. Map “stop” to `stand`. Never invent an action.

The connect tool opens SSH as `pi` to the selected TonyPi host. If its control service is down, it runs `cd ~/wtlite && ./strt.sh` through that SSH session and waits for port 8082. The disconnect tool sends `stand` and closes the SSH connection. A new glasses session clears the selected robot and closes its connection.

Uncounted forward and backward actions wait for the configured movement interval
before sending `stand`. Turns and counted steps wait for their stock action frames
before the workflow advances. The tool checks the allowed actions and robot connection
before sending HTTP requests.
