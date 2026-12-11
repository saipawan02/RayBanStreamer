# TonyPi connection

The spoken **connect TonyPi** request calls `connect_tonypi` in `tools.py`. It checks both HTTP services and opens SSH as `pi` to the configured robot host when a new connection or service restart is needed. Port 8082 has no read-only health route, so `GET /` returning 404 confirms that its action server responded. The head and hand service must return 200 from `GET /status` on the configured `TONYPI_HH_PORT` (default 8084). If the action service is unavailable, it runs:

```sh
cd ~/wtlite && ./strt.sh
```

If the head and hand service is unavailable, it starts `python3 hand_head_server_3.py` from `~/wtlite`. The tool reports success only after both HTTP checks pass. It keeps the SSH connection for the selected robot. A later `connect_tonypi` call rechecks both endpoints when the last successful check is at least 15 minutes old; it does not run a background timer. A failed check clears the in-memory connection state while the tool tries to restore the services. **Disconnect TonyPi** sends `stand` and closes the SSH connection. The services may remain running after disconnect.

The robot's SSH host key must already be trusted in `~/.ssh/known_hosts`. Use an SSH key or set `TONYPI_SSH_PASSWORD` in the ignored `voice_agent/.env` file. Never commit credentials.

`tonypi_set_head` sends JSON `{"pan": <pulse>, "tilt": <pulse>}` to
`POST http://<host>:8084/head` by default. Both pulse values must be integers
from 1000 to 2000. `TONYPI_HEAD_PORT` can override the head endpoint port.
For directional head requests, Gemini selects absolute pan and tilt values
within that range. Neutral is 1500 for each axis.

## TonyPi camera and target approach

`capture_tonipy_stream` reads one JPEG from TonyPi's `http://<host>:8081/stream`
feed and returns it to the model for a scene description. `tonypi_find_target`
measures a specified color and shape from the same feed. For a general visual
approach, Gemini selects one short `tonypi_visual_step` from the image; that tool
returns another frame before Gemini decides whether to move again. The visual
approach has no fixed action count and has no measured distance claim. The
workflow still has a time budget and can be cancelled. After a movement, Gemini
must call `tonypi_finish_approach` before reporting arrival. It checks whether
the target's supplied image bounds occupy much of the lower frame. Unclear,
lost, or blocked targets end the approach without a success claim.
If a frame cannot be read, the camera tool reconnects over SSH, restarts the
action and camera services with `~/wtlite/strt.sh`, and retries the frame once.
The robot has `strt.sh`; there is no `start.sh` in that folder.
The versioned robot-side camera server is `skills/tonypi/custom_stream.py`.
Deploy it as `~/wtlite/custom_stream.py` when rebuilding TonyPi. It opens the
camera's `/dev/v4l/by-id/*-video-index0` path, so a USB reconnection can change
`/dev/video0` to another number without breaking the next service restart.

An exact stopping gap needs a measured width. With TonyPi already at that gap and
the target centered, explicitly request `tonypi_calibrate_target`; it measures
the target's width without moving and stores it for the current agent session.
For a persistent red-ball calibration, set `TONYPI_BALL_STOP_WIDTH_PX` in
`voice_agent/.env` to that measured width and restart the agent. The older
calibrated contour approach still refuses to move without this width; the visual
step flow does not require it.

## Preview an overhead greeting

Run from `voice_agent`. This direct tool call previews the structured plan locally.

```python
from skills.tonypi.skill import create_skill

robot = create_skill({}, dry_run=True)
print(robot.execute("tonypi_arm_motion", {"steps": [
    {"type": "move_to_pose", "pose": "hands_up", "side": "right", "duration_ms": 1800},
    {"type": "oscillate", "side": "right", "offset": 20, "cycles": 3, "duration_ms": 450},
    {"type": "move_to_pose", "pose": "rest", "side": "right", "duration_ms": 1800},
]}))
```

To test text-to-tool routing with the configured Gemini model, run
`python main.py --dry-run --no-feedback --text "Hey Glasses, connect TonyPi" --text "Hey Glasses, raise right hand over the head to say hi"`.
Live plans preflight the Pi service's reported limits and require exact target
acknowledgments for each frame. The tested 0–1000 pulse range applies to the
measured motion tool. Live clearance and the appearance of the elbow wave
depend on the robot's physical setup. Workflow cancellation stops further
frames. A frame already dispatched can continue until the robot finishes it.
