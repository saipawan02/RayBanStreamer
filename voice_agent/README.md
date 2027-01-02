# Voice Agent

The laptop agent decodes the glasses audio track over `rtsp://localhost:8554/glasses`, transcribes it locally with Whisper `base.en`, and speaks results through the glasses. Spoken commands begin with **Hey Glasses**. The robot connection stays open across glasses stream restarts until you disconnect or stop the agent.

In the Control Room, type a command in **Agent activity** and select **Send**. Typed
commands use the same Gemini workflow and display replies in the page and activity
timeline. They work without glasses audio. The dashboard forwards requests to the
agent's loopback listener on port 8093.

The voice runtime lives in `agent.py`. At startup, `main.py` discovers packages under `voice_agent/skills/` and gives Gemini their function declarations and operating instructions. Each package contains instructions in `skills.md`, registration in `skill.py`, and device actions in `tools.py`.

The agent supplies the last three completed user commands and final replies as context
for follow-up requests. Tool calls and intermediate tool results are kept only within
their own command. This short memory resets when the glasses session changes or the
agent restarts.

`workflow.py` runs one shared LangGraph for all skills. Gemini selects the tool calls
for normal spoken requests. LangGraph executes the calls in order and gives Gemini their
results before it selects more actions or replies. A run allows six tool calls
and checks a 90-second deadline between steps. An in-flight device call is bounded by its
own timeout. The Control Room shows workflow start, tool steps, and completion. Run state
stays in memory. Temporary model failures get one retry at the current decision. A completed
tool is never replayed by that retry. **Hey Glasses, stop** bypasses the normal command queue and Gemini,
cancels the run, discards older queued commands, and requests a robot stop.

Whisper recognizes freely worded requests. The acoustic wake phrase still applies.

Name a robot (**"Hey Glasses, what is the status of Reachy?"**) and the agent uses that robot directly, without looking at the camera. Leave it unnamed (**"Hey Glasses, what is the status of this robot?"**) and the agent says "Let me check the camera to see which robot you mean", runs `identify_device` on the current glasses frame, then finishes the request with that robot's tools. If the image is unclear, it asks which robot you mean and sends no action. Follow-ups such as **"make it wave"** stay with the robot from the current conversation; saying "this robot" checks the camera again. A background reader holds only the newest camera frame in memory; an old frame or a frame from another session is rejected.

## Setup

```bash
python3 -m venv voice_agent/.venv
voice_agent/.venv/bin/pip install -r voice_agent/requirements.txt
```

Set `LLM_PROVIDER=gemini`, `LLM_PROVIDER=qwen`, or `LLM_PROVIDER=claude` in the ignored `voice_agent/.env` file (or shell). `model_loader.py` selects the provider and its model from these settings. Gemini is the default and requires `GEMINI_API_KEY`; `GEMINI_MODEL` defaults to `gemini-3.5-flash-lite` and `GEMINI_THINKING_LEVEL` to `high`. Qwen uses `QWEN_URL` (default `http://192.168.1.2:8080/v1/chat/completions`), `QWEN_MODEL` (default `qwen`), and optional `QWEN_API_KEY`. Claude uses `ANTHROPIC_API_KEY` (or `CLAUDE_API_KEY`), `CLAUDE_MODEL` (default `claude-sonnet-4-6`), and `CLAUDE_EFFORT` (default `low`). Set the model ID available to your account. Shell variables override the file; `--llm-provider` and `--model` override the selected provider and model. Set `TONYPI_HOST` and `CAST_SINK_NAME` in the same file. Restart the voice agent after changing provider settings.

MiniCPM-o is also available as `LLM_PROVIDER=minicpm`. Set `MINICPM_URL` to the
deployed gateway origin, for example `https://192.168.1.2:8006`. The current demo
certificate is self-signed, so set `MINICPM_INSECURE=1` only on a trusted LAN until
the gateway has a trusted certificate. `MINICPM_TOKEN` is optional if the gateway
requires bearer authentication. Install the updated requirements, then launch
`python main.py --llm-provider minicpm` from `voice_agent/`. The common workflow
still validates and executes registered skill tools. MiniCPM uses an application
level JSON bridge because its realtime chat endpoint does not emit native tool calls;
unknown tools and malformed decisions stop before execution. Local wake detection
still gates commands. With MiniCPM selected, captured commands are transcribed by
MiniCPM using the gateway's audio chat API; the other providers retain local Whisper.
Glasses replies still use the Android app's existing text-to-speech. Selecting Gemini,
Qwen, or Claude keeps their existing routing paths.

Set `TONYPI_HOST=192.168.1.7` or override the service origin with `TONYPI_URL`.
The voice skill reads /skills.md and discovers the balance tools at /mcp on port 8085.
Keep the balance service as the sole servo controller. The standalone MCP bridge
is separate from the voice skill. The direct camera stream uses port 8081.

Start the glasses backend with `./start-all.sh`, set the phone's Server Host to this laptop's current Wi-Fi IP, tap **Voice → Listen**, and start a voice or camera stream. Runtime service logs, Cast helper logs, FFmpeg logs, and the Control Room event history are stored under the repository's ignored `logs/` directory.

```bash
voice_agent/.venv/bin/python voice_agent/main.py --robot-host 192.168.1.7
```
Say “Hey Glasses, TonyPi status” or “Hey Glasses, TonyPi wave”.
Use “Hey Glasses, stop” to request a stop after the current step cycle.


To project the built-in slide, say **“Hey Glasses, project sample”** or **“Hey Glasses, show welcome slide.”** Say **“Hey Glasses, cast TonyPi stream”** to cast TonyPi’s camera feed, or provide a local PDF/file path or HTTP(S) page/stream URL as the Cast skill’s `source`. Say **“Hey Glasses, stop projector”** to end the cast. The projector skill starts `project_tools/cast-projector.ps1` in a dedicated Chrome process and uses the discovered receiver name `DBOD02` by default. Override it with `--projector-sink-name NAME` or `CAST_SINK_NAME=NAME`. RTSP must be converted to a browser-compatible HTTP/HLS/MJPEG stream first.

The helper can also be run directly:

```powershell
powershell -ExecutionPolicy Bypass -File .\project_tools\cast-projector.ps1 -Sample
powershell -ExecutionPolicy Bypass -File .\project_tools\cast-projector.ps1 -Url http://192.168.1.9:8081/stream
powershell -ExecutionPolicy Bypass -File .\project_tools\cast-projector.ps1 -FilePath .\slides\demo.pdf
```

## Add a skill

## Local speech recognition

`WHISPER_BEAM_SIZE` defaults to 1 for faster greedy decoding (set 5 to compare).
Silero filters audio at probability 0.6 with a minimum 250 ms speech span before
decoding; the transcript is no longer primed with robot names. Events include
`transcription_started` and `transcription_timing`: queue wait, VAD time, inference
time (including consumption of Whisper's lazy segments), and total time after
capture. RTF is processing time divided by captured audio duration; values above
1 mean processing is slower than that audio's duration. These timings exclude
upstream media delay and browser polling. The test page shows timings per transcript.

For an isolated test, stop the normal voice listener and run
`.\.venv\Scripts\python.exe main.py --transcription-test` from `voice_agent/`.
Open `/transcription.html` on the Control Room (port 8090), then start glasses
audio streaming. Test mode emits final `transcription_test` text and immediate
`wake_detected` events (green in the UI), transcribes speech without requiring a
wake phrase, and never routes speech to Gemini or device actions. The dashboard
event service must remain running. This listener hosts the event feed on port
8093 and rejects command execution with a test-mode response.

The speech pipeline uses sherpa-onnx keyword spotting for
`Hey Glasses`, then Whisper `base.en` on CPU with int8 weights. It runs in one
background worker only after acoustic activation. The small 3.3M keyword model
listens continuously. In normal agent mode its token timestamps trim earlier
wake audio from the command capture, with an approximate 80 ms token-boundary
margin; an older detector without timestamps retains a 250 ms tail. This is
approximate trimming, so a short wake-word tail may remain to avoid clipping the
first command word. Wake stripping also remains after transcription. Test mode
intentionally retains all speech. Whisper accepts command audio, not text.
Speech capture continues while it transcribes. `Stop robot`
and `Cancel workflow` use the small detector to interrupt without waiting for Whisper.
Say the wake phrase before each command. A pause of about 0.8 seconds ends capture;
capture is capped at 15 seconds. Unfinished audio is discarded on stream reconnect.

Download the English sherpa keyword model
`sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01` from the upstream
`kws-models` release into `voice_agent/models/`. Download Whisper once with:

```powershell
.\.venv\Scripts\python.exe -c "from faster_whisper import WhisperModel; WhisperModel('base.en', device='cpu', compute_type='int8', download_root='models/whisper')"
```

After download, recognition runs offline. Configure `WHISPER_MODEL`,
`WHISPER_DEVICE`, `WHISPER_COMPUTE_TYPE`, `WAKE_MODEL_DIR`, and
`SPEECH_START_DELTA_DB` and `SPEECH_RELEASE_DELTA_DB` in `.env` when needed.
Endpoint detection learns background levels from the lower-energy idle audio over
about five seconds and freezes that estimate during each command. Speech starts at
8 dB above background and continues down to 4 dB above background by default.
This hysteresis reduces toggling near the threshold. A stream reconnect resets the
estimate. Sudden noise changes during a command can still delay endpoint detection;
the 15-second capture limit remains in effect. These margins may require tuning.
Indian-English accuracy and wake false triggers must be measured with real glasses audio.

## Skill package interface

The shared `prompt.py` contains only routing and execution policy. Put device behavior,
calibration, and completion rules in the package's `skills.md`, with precise tool
descriptions in `skill.py`. The prompt automatically includes each registered skill's
instructions, state, and owned tool names. No shared prompt edits or spoken-phrase
routing rules are needed when adding a package. Use unique device-qualified tool names.
An optional `description` attribute supplies a capability summary; otherwise the catalog
uses `visual_description`. Connection state does not remove a skill from the catalog.

Check `GET http://127.0.0.1:8093/health` to see the PID, skills, and tool names of the
process actually serving Control Room commands. A second server on that port now fails
startup instead of silently sharing the port or continuing without text input.

Create `skills/<name>/skill.py` with `create_skill(settings, *, dry_run)`. Return an object
with an `identifier`, `instructions`, `tool_schemas`, `execute(name, arguments)` (returns a
short spoken result), and `reset()`. Descriptions and schemas tell Gemini how to select the
tools. Validate arguments in the handler and honour `dry_run` before changing devices.
Return `ToolFailure(message)` if a failure should end the current run. Long-running tools
can implement `execute_step(name, arguments, cancel)` and check the supplied event before
doing work and during waits. A connected device skill can expose `emergency_stop()` for
the priority stop path. Other skills can continue to implement only `execute()`.
Tool descriptions and skill instructions guide Gemini without a restricted speech grammar.
Restart to load changes. To enable only certain packages, set
`VOICE_AGENT_SKILLS=tonypi,cast_projector` to the names you want.

Skills can share camera sources by exposing `stream_resources`, a list of dictionaries
with `name`, `aliases`, and `url` fields. The agent binds these at startup so the projector
can resolve commands such as “Hey Glasses, cast the stream from TonyPi” using the robot
skill's configured host. New providers need no projector-specific URL mapping.

## Phone transcript or audio input

Set `VOICE_INPUT=meta_dat` in `voice_agent/.env` when the phone uses Meta DAT
transcripts. This keeps phone transcripts as the single command source, including
while voice audio is uploading, and avoids a second acoustic wake gate or duplicate
execution on the laptop. Media recording remains available. Restart the agent
after changing this setting. `VOICE_INPUT=audio` (the compatibility default) uses
laptop keyword spotting and the selected audio transcriber instead.

In the Android Stream tab, choose **Camera + transcript (Meta speech)** (the default)
or **Camera + voice audio (laptop Whisper)** before starting streaming. The selection
is saved on the phone. Stop streaming before changing it.

Transcript mode starts the DAT speech listener when the camera starts, keeps video
upload enabled, and sends only final transcripts containing "Hey Glasses" to the
configured host on port 8090. The phone removes any speech before the wake phrase;
other transcripts remain on the phone. Every uploaded segment must contain the wake
phrase, including "Hey Glasses, stop robot".
The Control Room proxies `/api/agent/transcript` to the loopback agent `/transcript`
endpoint. This uses the existing dashboard connection, including its USB tunnel.
Partial and unactivated transcripts remain visible on the phone. The agent logs uploaded text with
`source: meta_dat`, checks the existing wake gate, and queues activated commands.
Duplicate IDs are ignored; stale queued commands are discarded. Stop requests
bypass the normal command queue. Normal requests still use Gemini for tool selection.

Audio input sends camera audio for laptop keyword spotting and transcription.
With `VOICE_INPUT=meta_dat`, phone transcripts remain the command source even if
media audio upload is enabled; the laptop does not run a second recognizer.
Keep the full agent and Control Room running in either mode.

## RoSPug configuration

The `rospug` skill uses `ROSPUG_URL` (default `http://192.168.1.5:8765`). If the robot requires bearer authentication, set `ROSPUG_TOKEN` in the ignored `.env` file.
Its `rospug_health` tool checks `/health`, `rospug_read_skill` reads `/skill.md`,
and `rospug_list_tools` discovers the robot's tools from the streamable HTTP
MCP endpoint at `/mcp`. The agent reads the robot's live `/skill.md` for its prompt;
there is no local RoSPug instructions copy. After discovery, `rospug_call_tool`
validates arguments against the returned schema and invokes one MCP tool, with
`robot_status` checks before and after actions. No robot action is retried.
Add `rospug` to `VOICE_AGENT_SKILLS` if that setting restricts enabled skills,
then restart the agent. The robot must be reachable from the agent host.

The separate `pugruns` skill reads RoSPug's recorded run reports from `PUGRUNS_URL`
(default `http://192.168.1.6:8010`). It reads the server's live `/skill.md` and
discovers read-only MCP report tools at `/mcp`. Set `PUGRUNS_TOKEN` only if that
server requires bearer authentication. Include `pugruns` in `VOICE_AGENT_SKILLS`
if you restrict enabled skills. Archived snapshots are labeled as historical
views and do not change the agent's live camera viewpoint.

## Reachy Mini configuration

The `reachy_mini` package uses `REACHY_MINI_URL` (default
`http://192.168.1.2:8091`). It reads `/skill.md`, checks `/status`, and discovers
the nine control tools at the streamable HTTP `/mcp` endpoint. The registered skill
is named `reachy-mini`; add `reachy_mini` to `VOICE_AGENT_SKILLS` if you restrict
loaded packages. The wrapper validates arguments against live MCP schemas and
checks status before and after settings changes. Reconnect, wake, and sleep wait
for a confirmed result. Set `REACHY_MINI_TOKEN` only if the app is later configured
to require bearer authentication. The robot must be reachable from the agent host.

## Test without moving TonyPi

```bash
voice_agent/.venv/bin/python voice_agent/main.py --dry-run --no-feedback \
  --image path/to/tonypi.jpg \
  --text 'Hey Glasses, wave'
```

Dry runs still use the selected model but simulate TonyPi calls without contacting the robot.
