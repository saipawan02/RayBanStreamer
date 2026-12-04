# Voice Agent

The laptop agent decodes the audio track from either glasses voice or camera streaming over `rtsp://localhost:8554/glasses`, transcribes it with the local Vosk model, asks Gemini to choose one declared tool, and speaks the tool result through the glasses. Every command must begin with **Hey Glasses**. The selected robot stays in memory for the active glasses session and clears when that session changes.

The voice runtime lives in `agent.py`. `main.py` registers the TonyPi skill from `skills/tonypi/`. That folder contains operating instructions in `skills.md`, robot actions in `tools.py`, and robot setup material. The agent reads the skill instructions when routing each command.

With the camera and voice stream active, say **"Hey Glasses, start this robot"** while pointing at TonyPi. The agent captures one frame from the existing RTSP stream, checks that it belongs to the active glasses session, identifies a registered robot, and connects its skill. Say **"Hey Glasses, what robot is this"** to identify it without connecting. If the image is unclear, the agent asks you to try again.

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

Try **“Hey Glasses, connect TonyPi”**, then **“Hey Glasses, wave”** or **“Hey Glasses, turn left.”** Say **“Hey Glasses, stop”** to issue `stand`, or **“Hey Glasses, disconnect TonyPi”** to clear the selection. If no robot is selected, the glasses say to connect first.

## Test without moving TonyPi

```bash
voice_agent/.venv/bin/python voice_agent/main.py --dry-run --no-feedback \
  --text 'Hey Glasses, connect TonyPi' \
  --text 'Hey Glasses, move forward'
```

The dry run still calls Gemini, but prints robot actions instead of sending them. The action tool accepts only `forward`, `backward`, `turn_left`, `turn_right`, `stand`, and `wave`. Movement requests send a matching action from `skills/tonypi/watchtowerlite.html`, wait 0.8 seconds, then send `stand`. The TonyPi page documents action URLs but not a physical-completion acknowledgement, so an HTTP success confirms service acceptance only. Keep the robot in a clear space for live movement tests.

To test visual identification with a local JPEG and no camera stream, add `--image path/to/frame.jpg` and use `--text 'Hey Glasses, start this robot'`. This still calls Gemini, while `--dry-run` suppresses robot HTTP actions.
