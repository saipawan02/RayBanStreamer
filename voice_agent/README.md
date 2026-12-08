# Voice Agent

The laptop agent decodes the audio track from either glasses voice or camera streaming over `rtsp://localhost:8554/glasses`, transcribes it with the local Vosk model, asks Gemini to identify the robot and choose an action in one request, and speaks the result through the glasses. Every command must begin with **Hey Glasses**. The robot connection stays open across glasses stream restarts until you disconnect or stop the agent.

The voice runtime lives in `agent.py`. `main.py` registers the TonyPi skill from `skills/tonypi/` and the Google Cast projector skill from `skills/cast_projector/`. Each skill contains operating instructions in `skills.md`, registration and routing in `skill.py`, and executable actions in `tools.py`; the agent reads the selected skill instructions when routing each command. New voice-agent skills must be created under `voice_agent/skills/<skill_name>/`, not under the repository's top-level `project_tools/` directory.

With the camera and voice stream active, point at TonyPi and say **"Hey Glasses, what is this?"** The agent takes a recent frame, asks Gemini to identify the robot and answer, then connects TonyPi. A first **"Hey Glasses, wave"** also identifies and connects before acting. Later commands use the retained connection without another image request. If the image is unclear, the agent says it is unsure and sends no action. A background reader holds only the newest camera frame in memory; an old frame or a frame from another session is rejected.

## Setup

```bash
python3 -m venv voice_agent/.venv
voice_agent/.venv/bin/pip install -r voice_agent/requirements.txt
```

Set `GEMINI_API_KEY` in your shell, or put `GEMINI_API_KEY=your-key` in the ignored `voice_agent/.env` file. The default model is `gemini-3.5-flash-lite`; override with `--model` or `GEMINI_MODEL`. The agent sends recognized command text to Gemini. Its key stays on the laptop.

For TonyPi SSH, use an authorized key or set `TONYPI_SSH_PASSWORD` in the ignored `voice_agent/.env` file. The robot's host key must already be in this laptop's `~/.ssh/known_hosts`; see `skills/tonypi/setup.md`. On **connect TonyPi**, the tool opens SSH, runs `cd ~/wtlite && ./strt.sh` if port 8082 is down, and checks the control service before reporting success. On **disconnect TonyPi**, it sends `stand` and closes its SSH connection. The service started by `strt.sh` may remain running after SSH closes.

Start the glasses backend with `./start-all.sh`, set the phone's Server Host to this laptop's current Wi-Fi IP, tap **Voice → Listen**, and start a voice or camera stream.

```bash
voice_agent/.venv/bin/python voice_agent/main.py --robot-host 192.168.1.9
```

Say **“Hey Glasses, wave”** or **“Hey Glasses, turn left.”** Gemini selects the action using the current camera frame when no robot is connected, and the TonyPi tool connects automatically. Once connected, actions reuse that connection. You can still say **“Hey Glasses, connect TonyPi”** explicitly. Say **“Hey Glasses, stop”** to issue `stand`, or **“Hey Glasses, disconnect TonyPi”** to close the connection. After disconnect, the next unnamed action needs a current camera frame again.

To project the built-in slide, say **“Hey Glasses, project sample”** or **“Hey Glasses, show welcome slide.”** Say **“Hey Glasses, stop projector”** to end the cast. The projector skill starts `project_tools/cast-projector.ps1` in a dedicated Chrome process and uses the receiver name `DBOD02` by default. Override it with `--projector-sink-name DBOX02` or `CAST_SINK_NAME=DBOX02`.

## Test without moving TonyPi

```bash
voice_agent/.venv/bin/python voice_agent/main.py --dry-run --no-feedback \
  --image path/to/tonypi.jpg \
  --text 'Hey Glasses, wave'
```

The dry run still calls Gemini, but prints robot actions instead of sending them. The action tool accepts only `forward`, `backward`, `turn_left`, `turn_right`, `stand`, and `wave`. Movement requests send a matching action from `skills/tonypi/watchtowerlite.html`, wait 0.8 seconds, then send `stand`. The TonyPi page documents action URLs but not a physical-completion acknowledgement, so an HTTP success confirms service acceptance only. Keep the robot in a clear space for live movement tests.

`--image` supplies a local JPEG in place of a live camera frame. This still calls Gemini, while `--dry-run` suppresses robot HTTP actions.
