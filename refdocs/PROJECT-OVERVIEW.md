# Project Components and Connections

This project captures video, audio, and motion data from Ray-Ban Meta glasses. An Android phone bridges the glasses to laptop/server services. Those services record streams, store telemetry, and make live media available to viewers, analysis code, and a voice-controlled robot agent.

## How data moves

```mermaid
flowchart LR
    G[Ray-Ban Meta glasses] -->|Meta wearable SDK| P[Android app]
    P -->|video and audio WebSocket :8001| R[Media relay]
    P -->|IMU and events WebSocket :8000| T[Telemetry receiver]
    P <-->|control WebSocket :8001| R
    R -->|FFmpeg publishes RTMP| M[MediaMTX]
    M -->|live RTSP :8554| V[Voice agent and GPU readers]
    M -->|fMP4 recording| D[Recordings]
    T -->|Parquet and session metadata| E[Telemetry data]
    V -->|TonyPi HTTP actions| B[TonyPi control service]
    V -->|speech request via relay| R
```

The arrows describe the implemented local streaming path. The `glasses` MediaMTX path carries either audio alone or camera video with audio. A session ID links the phone's media, telemetry, and control connections. `TECH-01-architecture-and-contracts.md` contains detailed schemas and the time model, including an earlier SRT-based media design.

## Components and why they matter

| Component | Responsibility and connection | Why it matters |
| --- | --- | --- |
| Glasses and Android app, `android/app/` | `CameraManager` manages the Meta SDK session. Capture pipelines receive video, audio, and motion. `MediaUplink`, `TelemetryUplink`, and `ControlUplink` connect to the server. `MainActivity` exposes stream and voice controls. | The phone is the bridge between the wearable hardware and network services. It assigns sessions and decides which streams to upload. |
| Media relay, `server/relay/app_task8.py` | Accepts camera or audio WebSocket media on port 8001. FFmpeg publishes it to MediaMTX over local RTMP. Its control endpoints track sessions and carry spoken feedback back to the phone. | Converts the phone's frame protocol into a stream that ordinary media readers can consume, while keeping speech feedback tied to a session. |
| MediaMTX, `server/mediamtx/` | Serves the `glasses` stream over RTSP on port 8554 and records fragmented MP4 under the configured recordings directory. | Gives live viewers and processors one media source and retains a recording for later inspection. |
| Telemetry receiver, `server/telemetry/app/` | Accepts IMU batches and events on port 8000, maintains session metadata, and writes Parquet parts under `DATA_ROOT/data/<session_id>/`. | Preserves motion samples and timing events for analysis alongside the media recording. |
| Voice agent, `voice_agent/agent.py`, `main.py`, and `vision.py` | Reads audio from RTSP, uses Vosk for speech recognition, routes commands through Gemini, and requests spoken replies through the relay. For visual commands, it captures a camera frame and matches it to a registered skill. | Lets the wearer control connected tools by voice and refer to a robot seen by the camera. |
| TonyPi skill, `voice_agent/skills/tonypi/` | `skills.md` explains command use. `skill.py` describes the robot and registers tools. `tools.py` validates and sends its allowed HTTP actions. | Keeps robot-specific knowledge and movement limits out of the general agent. The TonyPi control service must already be reachable. |
| GPU readers, `gpu/glasses_reader/` | Read live RTSP or recorded media and load telemetry. Reader modules expose frames, audio, offsets, and synchronized session views. | Provide a reusable input layer for later analysis without changing capture or storage services. |
| Tools and scripts, `project_tools/` and root `*.sh` | Start and check services, build the Android app, publish synthetic inputs, and validate sessions and synchronization. | Support development and diagnosis across the phone, media, and telemetry paths. |

Video and audio carry stream timestamps, while IMU samples carry device timestamps. The phone also emits clock-anchor events. Keeping these original values lets the GPU readers calculate offsets and align motion with recorded frames during analysis.

## A camera command end to end

1. The phone starts a camera and voice stream. Video and audio travel together through the relay to MediaMTX.
2. The voice agent reads the RTSP audio track. After “Hey Glasses, start this robot,” it captures a frame from that same RTSP path and checks the active media session.
3. Gemini matches the frame against registered skill descriptions. A TonyPi match selects its skill. The skill connects to TonyPi's configured HTTP control service.
4. The agent sends a response through the relay's control endpoint. The Android app plays the reply through its speech path.

An audio-only stream supports spoken commands that name TonyPi, while visual identification requires camera video. The visual match currently uses a written description of TonyPi. Identification from a live camera has not yet been verified with the physical robot.

## Storage and operation

`./start-all.sh` starts MediaMTX, the telemetry receiver, and the media relay. Run the voice agent separately with `voice_agent/main.py`. `./check-services.sh` checks the stack, and `./stop-all.sh` stops it. The phone's server host and token must match the running services. Local `.env` files hold service credentials and are ignored by Git.

MediaMTX writes recordings under its configured `DATA_ROOT/recordings`. The telemetry service writes per-session data under `DATA_ROOT/data`. `gpu/glasses_reader/` joins these outputs for offline work and can consume RTSP for live work. See the root `README.md` for setup commands, `voice_agent/README.md` for robot commands, and `TECH-06-testing-and-operations.md` for verification procedures.
