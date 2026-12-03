# DAT 1.1.0 Voice Compatibility Spike

The Android build resolves the DAT 1.1.0 core and speech modules. Meta's SDK speech guide describes recognition as on-device on connected glasses. The app consumes final transcriptions in Kotlin and keeps recognition scoped to the foreground activity. Offline operation after setup and any connectivity required for **Hey Meta** invocation still require separate device tests.

ADB detected a Samsung SM-M305F with the Meta AI companion app. The local DAT application ID and client token are set to their defaults. Register the Android package `com.glassesstream.debug` for Voice Invocations and Speech in Wearables Developer Center, configure the spoken app name, supply the app ID and token in `android/local.properties`, and pair a Ray-Ban Meta Gen 1. App installation alone cannot complete the spoken or Bluetooth interruption tests.

| Physical test | Result |
| --- | --- |
| Cold and warm invocation, acknowledgement, and session readiness | Pending registered app and wearer |
| Speech with phone internet disabled after session setup | Pending |
| Speech with camera, video-only capture, and a spoken stop | Pending |
| Speech with camera and DAT in-stream PCM, plus a spoken stop | Pending |
| Speech with standalone HFP AudioRecord, camera off, plus a spoken stop | Pending |
| Speech after interruption, pause/resume, and Bluetooth reconnect | Pending |
| No relay or telemetry traffic while listening with a backend configured | Pending network inspection |

The voice commands now attempt camera-free HFP capture for "start voice stream" and DAT camera plus PCM for "start camera stream". A local PCM-only WebSocket smoke test passed against the relay and MediaMTX. Physical microphone routing, Speech coexistence, and spoken stop commands remain pending on glasses. Use the Voice tab's media status to inspect failures. Record SDK capability and speech states, upload track types, and interruption recovery in the test log. If DAT Speech is exclusive with capture, evaluate offline ASR against the active audio path.
