# Voice Agent

The laptop agent decodes the glasses audio track over `rtsp://localhost:8554/glasses`, transcribes it with Vosk, and speaks results through the glasses. Spoken commands begin with **Hey Glasses**. The robot connection stays open across glasses stream restarts until you disconnect or stop the agent.

In the Control Room, type a command in **Agent activity** and select **Send**. Typed
commands use the same Gemini workflow and display replies in the page and activity
timeline. They work without glasses audio. The dashboard forwards requests to the
agent's loopback listener on port 8093.

The voice runtime lives in `agent.py`. At startup, `main.py` discovers packages under `voice_agent/skills/` and gives Gemini their function declarations and operating instructions. Each package contains instructions in `skills.md`, registration in `skill.py`, and device actions in `tools.py`.

`workflow.py` runs one shared LangGraph for all skills. Gemini selects the tool calls
for normal spoken requests. LangGraph executes the calls in order and gives Gemini their
results before it selects more actions or replies. A run allows six tool calls
and checks a 90-second deadline between steps. An in-flight device call is bounded by its
own timeout. The Control Room shows workflow start, tool steps, and completion. Run state
stays in memory. Temporary model failures get one retry at the current decision. A completed
tool is never replayed by that retry. **Hey Glasses, stop** bypasses the normal command queue and Gemini,
cancels the run, discards older queued commands, and requests a robot stop.

Vosk's default grammar favours the registered phrases. Launch `main.py --open-vocabulary`
to try freely worded multi-step requests on the glasses. The wake phrase still applies.

With the camera and voice stream active, point at TonyPi and say **"Hey Glasses, what is this?"** The agent takes a recent frame, asks Gemini to identify the robot and answer, then connects TonyPi. A first **"Hey Glasses, wave"** also identifies and connects before acting. Later commands use the retained connection without another image request. If the image is unclear, the agent says it is unsure and sends no action. A background reader holds only the newest camera frame in memory; an old frame or a frame from another session is rejected.

## Setup

```bash
python3 -m venv voice_agent/.venv
voice_agent/.venv/bin/pip install -r voice_agent/requirements.txt
```

Set `GEMINI_API_KEY` in your shell or the ignored `voice_agent/.env` file. Set `GEMINI_MODEL` to select a model ID (default `gemini-3.5-flash-lite`). `GEMINI_THINKING_LEVEL` defaults to `high`. Shell variables override the file, and `--model` and `--thinking-level` override both. Set `TONYPI_HOST` and `CAST_SINK_NAME` in the same file. The startup log shows the effective model, thinking level, and loaded skills.

For TonyPi SSH, use an authorized key or set `TONYPI_SSH_PASSWORD` in the ignored `voice_agent/.env` file. The robot's host key must already be in this laptop's `~/.ssh/known_hosts`; see `skills/tonypi/setup.md`. On **connect TonyPi**, the tool opens SSH, runs `cd ~/wtlite && ./strt.sh` if port 8082 is down, and checks the control service before reporting success. On **disconnect TonyPi**, it sends `stand` and closes its SSH connection. The service started by `strt.sh` may remain running after SSH closes.

Start the glasses backend with `./start-all.sh`, set the phone's Server Host to this laptop's current Wi-Fi IP, tap **Voice → Listen**, and start a voice or camera stream.

```bash
voice_agent/.venv/bin/python voice_agent/main.py --robot-host 192.168.1.9
```

Say **“Hey Glasses, wave”** or **“Hey Glasses, turn left.”** Gemini selects the action using the current camera frame when no robot is connected, and the TonyPi tool connects automatically. Once connected, actions reuse that connection. You can still say **“Hey Glasses, connect TonyPi”** explicitly. Say **“Hey Glasses, stop”** to issue `stand`, or **“Hey Glasses, disconnect TonyPi”** to close the connection. After disconnect, the next unnamed action needs a current camera frame again.

To project the built-in slide, say **“Hey Glasses, project sample”** or **“Hey Glasses, show welcome slide.”** Say **“Hey Glasses, cast TonyPi stream”** to cast TonyPi’s camera feed, or provide a local PDF/file path or HTTP(S) page/stream URL as the Cast skill’s `source`. Say **“Hey Glasses, stop projector”** to end the cast. The projector skill starts `project_tools/cast-projector.ps1` in a dedicated Chrome process and uses the receiver name `DBOD02` by default. Override it with `--projector-sink-name DBOX02` or `CAST_SINK_NAME=DBOX02`. RTSP must be converted to a browser-compatible HTTP/HLS/MJPEG stream first.

The helper can also be run directly:

```powershell
powershell -ExecutionPolicy Bypass -File .\project_tools\cast-projector.ps1 -Sample
powershell -ExecutionPolicy Bypass -File .\project_tools\cast-projector.ps1 -Url http://192.168.1.9:8081/stream
powershell -ExecutionPolicy Bypass -File .\project_tools\cast-projector.ps1 -FilePath .\slides\demo.pdf
```

## TonyPi head, arm, and gripper controls

The agent launches the repository's `tonypi_mcp.py` locally on the first upper-body
request. It uses the agent's virtual environment and the same `TONYPI_HOST` as
the camera and body controls. For the combined `hand_head_server.py` service, set
`TONYPI_HH_PORT=8084` and `TONYPI_HEAD_PORT=8084`. To use the separate
`head_server.py`, set `TONYPI_HEAD_PORT=8083` while keeping the gripper port
on the combined service. Head status comes from the selected head endpoint.
The combined endpoint also reports hand status.

`tonypi_set_head` sends absolute pan and tilt values between 1000 and 2000.
The agent selects both values for directional head requests; neutral is 1500
on each axis. Restart the agent after changing the head endpoint port.

After connecting to TonyPi, try **“Hey Glasses, turn TonyPi's head left, then cast its camera.”**
The voice tools offer small directional head steps, head centering, and opening or
closing one gripper. Try “Hey Glasses, move both TonyPi arms forward” to use the
calibrated shoulder targets. Say “Hey Glasses, move the right arm out to the side”
to move one arm. The MCP server also accepts an explicitly named joint and pulse.
The priority stop sends `stand` to the body. An upper-body command already accepted
by the robot's service may still finish.

Set `TONYPI_MCP_ENABLED=0` to hide these tools. With `--dry-run` the agent simulates
their results without starting the MCP subprocess. The root `mcp.json` is a separate
editor configuration with its own address.

## Look around with TonyPi

For "TonyPi, look around," the agent calls `tonypi_scan_surroundings`. It moves
TonyPi's head through left, right, up, down, and center absolute positions and
returns a fresh camera frame from each. The agent describes the labeled views;
the head scan cannot see behind the robot.

## Approach a visual target

For an object such as a chair or red ball, Gemini first reads a fresh TonyPi
camera frame with `capture_tonipy_stream`. It can then choose one short
`tonypi_visual_step` to turn or step forward. Each step returns another camera
frame, which Gemini inspects before choosing a further movement. There is no
fixed action count; the workflow runs within a time budget and stops if the camera
cannot return a new frame. After moving, Gemini must call `tonypi_finish_approach`
before reporting arrival. The tool accepts a `very_close` target only when its
reported bounds fill much of the lower camera view; `blocked`, `lost`, and
`uncertain` stop without an arrival claim. This is a visual approach, not a measured claim that TonyPi reached
an exact gap. **"Hey Glasses, stop"** cancels the workflow.

For color and shape measurements, `tonypi_find_target` supports round and
rectangular silhouettes in red, orange, yellow, green, or blue. Finding a target
only reads TonyPi's camera.

To register recognizable targets for color and shape measurements, set
`TONYPI_TARGETS` in `voice_agent/.env` and restart the agent:

```dotenv
TONYPI_TARGETS={"red ball":{"color":"red","shape":"round"},"blue marker":{"color":"blue","shape":"rectangular"}}
```

For an optional exact gap with the older contour controller, center TonyPi's
head, place the object at the desired stopping distance, and use
`tonypi_calibrate_target` to measure its width. A persistent width can be set as
`stop_width_px` (24-160) in the profile. The visual step flow above does not
require this calibration. It relies on the model's interpretation of images, so
keep the path clear and stop if the object's position or the route is uncertain.

## Add a skill

Create `skills/<name>/skill.py` with `create_skill(settings, *, dry_run)`. Return an object
with an `identifier`, `instructions`, `tool_schemas`, `execute(name, arguments)` (returns a
short spoken result), and `reset()`. Descriptions and schemas tell Gemini how to select the
tools. Validate arguments in the handler and honour `dry_run` before changing devices.
Return `ToolFailure(message)` if a failure should end the current run. Long-running tools
can implement `execute_step(name, arguments, cancel)` and check the supplied event before
doing work and during waits. A connected device skill can expose `emergency_stop()` for
the priority stop path. Other skills can continue to implement only `execute()`.
Declare optional `phrases` to teach the Vosk command grammar, using spoken aliases that exist
in its vocabulary. Restart to load changes. To enable only certain packages, set
`VOICE_AGENT_SKILLS=tonypi,cast_projector` to the names you want.

Skills can share camera sources by exposing `stream_resources`, a list of dictionaries
with `name`, `aliases`, and `url` fields. The agent binds these at startup so the projector
can resolve commands such as “Hey Glasses, cast the stream from TonyPi” using the robot
skill's configured host. New providers need no projector-specific URL mapping.

## Test without moving TonyPi

```bash
voice_agent/.venv/bin/python voice_agent/main.py --dry-run --no-feedback \
  --image path/to/tonypi.jpg \
  --text 'Hey Glasses, wave'
```

The dry run still calls Gemini, but prints robot actions instead of sending them. The action tool accepts only `forward`, `backward`, `turn_left`, `turn_right`, `stand`, and `wave`. Movement requests send a matching action from `skills/tonypi/watchtowerlite.html`, wait 0.8 seconds, then send `stand`. The TonyPi page documents action URLs but not a physical-completion acknowledgement, so an HTTP success confirms service acceptance only. Keep the robot in a clear space for live movement tests.

`--image` supplies a local JPEG in place of a live camera frame. This still calls Gemini, while `--dry-run` suppresses robot HTTP actions.

To test the shared graph with two skills, run the equivalent of:

```bash
voice_agent/.venv/bin/python voice_agent/main.py --dry-run --no-feedback \
  --text 'Hey Glasses, connect Tony Pie' \
  --text 'Hey Glasses, check Tony Pi connection status and whether the projector is casting'
```
