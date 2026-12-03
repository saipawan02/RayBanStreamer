# TonyPi Voice Agent

The laptop agent decodes the audio track from either glasses voice or camera streaming over `rtsp://localhost:8554/glasses`, transcribes it with the local Vosk model, asks Gemini to choose one declared tool, and speaks the tool result through the glasses. Every command must begin with **Hey Glasses**. The selected robot stays in memory for the active glasses session and clears when that session changes.

## Setup

```bash
python3 -m venv tonypie/.venv
tonypie/.venv/bin/pip install -r tonypie/requirements.txt
```

Set `GEMINI_API_KEY` in your shell, or put `GEMINI_API_KEY=your-key` in the ignored `tonypie/.env` file. The default model is `gemini-3.5-flash-lite`; override with `--model` or `GEMINI_MODEL`. The agent sends recognized command text to Gemini. Its key stays on the laptop.

Start TonyPi's control service using the steps in `connection_script_tonypie.md` (`ssh pi@192.168.1.9`, then `cd wtlite && ./strt.sh`). Start the glasses backend with `./start-all.sh`, set the phone's Server Host to this laptop's current Wi-Fi IP, tap **Voice → Listen**, and start a voice or camera stream.

```bash
tonypie/.venv/bin/python tonypie/voice_agent.py --robot-host 192.168.1.9
```

Try **“Hey Glasses, connect TonyPi”**, then **“Hey Glasses, wave”** or **“Hey Glasses, turn left.”** Say **“Hey Glasses, stop”** to issue `stand`, or **“Hey Glasses, disconnect TonyPi”** to clear the selection. If no robot is selected, the glasses say to connect first.

## Test without moving TonyPi

```bash
tonypie/.venv/bin/python tonypie/voice_agent.py --dry-run --no-feedback \
  --text 'Hey Glasses, connect TonyPi' \
  --text 'Hey Glasses, move forward'
```

The dry run still calls Gemini, but prints robot actions instead of sending them. The action tool accepts only `forward`, `backward`, `turn_left`, `turn_right`, `stand`, and `wave`. Movement requests send a matching action from `watchtowerlite.html`, wait 0.8 seconds, then send `stand`. The TonyPi page documents action URLs but not a physical-completion acknowledgement, so an HTTP success confirms service acceptance only. Keep the robot in a clear space for live movement tests.
