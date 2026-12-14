#!/usr/bin/env python3
"""Watch live glasses streams, play them locally, and capture service/transcript logs."""

import argparse
import json
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
RTSP_URL = "rtsp://localhost:8554/glasses"
MESSAGES = (
    "The blue river is flowing past the old bridge.",
    "A silver kite is flying above the green field.",
    "The small red train arrives at noon today.",
    "Three bright stars are visible over the mountain.",
)


def get_json(url: str, timeout: float = 3) -> dict:
    with urlopen(url, timeout=timeout) as response:
        return json.load(response)


def stream_mode() -> str | None:
    """Ask MediaMTX if the path is live, then inspect its published tracks."""
    try:
        path = get_json("http://localhost:9997/v3/paths/get/glasses")
        if not path.get("ready"):
            return None
        track_names = [str(track).lower() for track in path.get("tracks", [])]
        if any(codec in track for track in track_names for codec in ("h265", "h264", "av1", "video")):
            return "camera"
        if any(codec in track for track in track_names for codec in ("audio", "aac", "opus")):
            return "audio"
        # Fallback for a MediaMTX version that reports unfamiliar track names.
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-rtsp_transport", "tcp",
             "-show_entries", "stream=codec_type", "-of", "json", RTSP_URL],
            capture_output=True, text=True, timeout=6, check=False,
        )
        if probe.returncode:
            return None
        tracks = {stream.get("codec_type") for stream in json.loads(probe.stdout).get("streams", [])}
        if "video" in tracks:
            return "camera"
        if "audio" in tracks:
            return "audio"
    except (URLError, TimeoutError, ValueError, subprocess.TimeoutExpired, OSError):
        pass
    return None


def send_test_message(log_dir: Path) -> None:
    message = secrets.choice(MESSAGES)
    try:
        sessions = []
        for _ in range(10):
            sessions = get_json("http://localhost:8001/control/sessions").get("sessions", [])
            if sessions:
                break
            time.sleep(2)
        if len(sessions) != 1:
            print(f"Speech test skipped: expected one connected app, found {len(sessions)}", flush=True)
            return
        request = Request(
            f"http://localhost:8001/control/{sessions[0]}/speak",
            data=json.dumps({"text": message}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        print(f"Backend speech sent: {message}", flush=True)
        with urlopen(request, timeout=50) as response:
            result = json.load(response)
        print(f"Backend speech result: {result['status']}", flush=True)
        with (log_dir / "speech.jsonl").open("a") as output:
            output.write(json.dumps({"text": message, "result": result}) + "\n")
    except (URLError, TimeoutError, ValueError, OSError, KeyError) as error:
        print(f"Backend speech failed: {error}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=int, default=0, help="seconds to monitor; 0 runs until Ctrl-C")
    parser.add_argument("--no-ffplay", action="store_true", help="capture logs without opening a player")
    parser.add_argument("--no-speech", action="store_true", help="skip backend test messages")
    args = parser.parse_args()

    log_dir = ROOT / "logs" / "live-tests" / datetime.now().strftime("%Y%m%d-%H%M%S")
    log_dir.mkdir(parents=True)
    print(f"Logs: {log_dir}", flush=True)
    processes: list[subprocess.Popen] = []
    files = []
    player: subprocess.Popen | None = None
    phone_reader: threading.Thread | None = None
    mode: str | None = None
    started_at = time.monotonic()

    def capture(name: str, command: list[str]) -> None:
        output = (log_dir / name).open("w")
        files.append(output)
        try:
            processes.append(subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT))
        except OSError as error:
            output.write(f"Could not start {' '.join(command)}: {error}\n")
            output.flush()

    def start_player(current_mode: str) -> subprocess.Popen:
        command = ["ffplay", "-nostats", "-rtsp_transport", "tcp"]
        if current_mode == "audio":
            command.append("-nodisp")
        command.append(RTSP_URL)
        output = (log_dir / f"ffplay-{current_mode}.log").open("a")
        files.append(output)
        print(f"Player: {' '.join(command)}", flush=True)
        return subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT)

    try:
        capture("telemetry.log", ["tail", "-n", "0", "-F", str(ROOT / "logs" / "telemetry.log")])
        capture("relay.log", ["tail", "-n", "0", "-F", str(ROOT / "logs" / "task8_relay.log")])
        capture("mediamtx.log", ["docker", "logs", "-f", "--tail", "0", "mediamtx"])
        phone_log = (log_dir / "phone.log").open("w")
        files.append(phone_log)
        phone = subprocess.Popen(
            ["adb", "logcat", "-v", "time", "-T", "1"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
        )
        processes.append(phone)

        def read_phone() -> None:
            assert phone.stdout is not None
            for line in phone.stdout:
                phone_log.write(line)
                phone_log.flush()
                if "GlassesTranscript" in line:
                    print("TRANSCRIPT " + line.strip(), flush=True)
            phone_log.flush()

        phone_reader = threading.Thread(target=read_phone, daemon=True)
        phone_reader.start()
        for name, url in (
            ("telemetry", "http://localhost:8000/health"),
            ("relay", "http://localhost:8001/health"),
            ("mediamtx", "http://localhost:9997/v3/paths/get/glasses"),
        ):
            try:
                print(f"{name}: {get_json(url)}", flush=True)
            except (URLError, TimeoutError, ValueError) as error:
                print(f"{name}: unavailable ({error})", flush=True)

        while not args.duration or time.monotonic() - started_at < args.duration:
            current = stream_mode()
            if current != mode:
                if player is not None:
                    player.terminate()
                    try:
                        player.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        player.kill()
                    player = None
                mode = current
                print(f"Stream: {mode or 'idle'}", flush=True)
                if mode:
                    if not args.no_ffplay:
                        player = start_player(mode)
                    if not args.no_speech:
                        threading.Thread(target=send_test_message, args=(log_dir,), daemon=True).start()
            elif mode and player is not None and player.poll() is not None:
                print(f"ffplay exited ({player.returncode}); retrying", flush=True)
                player = start_player(mode)
            time.sleep(2)
    except KeyboardInterrupt:
        pass
    finally:
        if player is not None and player.poll() is None:
            player.terminate()
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
        if phone_reader is not None:
            phone_reader.join(timeout=2)
        for output in files:
            output.close()
        print(f"Saved logs: {log_dir}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
