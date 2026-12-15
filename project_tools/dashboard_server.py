#!/usr/bin/env python3
"""Small dependency-free dashboard server for the local streaming session."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.error import HTTPError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
STATIC_ROOT = ROOT / "project_tools" / "dashboard"
EVENTS_PATH = ROOT / "logs" / "voice-agent-events.jsonl"
TELEMETRY_URL = os.environ.get("TELEMETRY_URL", "http://glasses-telemetry:8000")
RELAY_URL = os.environ.get("RELAY_URL", "http://glasses-relay:8001")
MEDIA_API_URL = os.environ.get("MEDIA_API_URL", "http://mediamtx:9997")
AGENT_HOST = "host.docker.internal" if Path("/.dockerenv").exists() else "127.0.0.1"
AGENT_URL = os.environ.get("VOICE_AGENT_URL", f"http://{AGENT_HOST}:8093").rstrip("/")


def fetch_json(url: str) -> dict:
    try:
        with urlopen(Request(url, headers={"Accept": "application/json"}), timeout=2) as response:
            return {"ok": True, "status": response.status, "data": json.load(response)}
    except HTTPError as error:
        return {"ok": False, "status": error.code, "error": str(error)}
    except (OSError, URLError, ValueError) as error:
        return {"ok": False, "error": str(error)}


def read_events(limit: int = 1000) -> list[dict]:
    try:
        result = fetch_json(f"{AGENT_URL}/events")
        if result.get("ok") and isinstance(result.get("data", {}).get("events"), list):
            events = result["data"]["events"][-limit:]
            if events:
                return events
    except (AttributeError, TypeError):
        pass
    if not EVENTS_PATH.is_file():
        return []
    try:
        lines = EVENTS_PATH.read_text(encoding="utf-8").splitlines()[-limit:]
        return [json.loads(line) for line in lines if line.strip()]
    except (OSError, ValueError):
        return []


def service_control(path: str, method: str = "GET") -> dict:
    try:
        with urlopen(Request(f"http://host.docker.internal:8091{path}", method=method), timeout=15) as response:
            return json.load(response)
    except (OSError, URLError, ValueError) as error:
        return {"error": str(error)}


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "MakersLabDashboard/1.0"

    def send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        if self.path == "/api/status":
            public_host = self.headers.get("Host", "127.0.0.1").split(":", 1)[0]
            self.send_json({
                "telemetry": fetch_json(f"{TELEMETRY_URL}/health"),
                "relay": fetch_json(f"{RELAY_URL}/health"),
                "media": fetch_json(f"{MEDIA_API_URL}/v3/paths/get/glasses"),
                "streams": {
                    "hls": f"http://{public_host}:8888/glasses/index.m3u8",
                    "rtsp": f"rtsp://{public_host}:8554/glasses",
                },
            })
            return
        if self.path == "/api/events":
            self.send_json({"events": read_events()})
            return
        if self.path == "/api/services":
            self.send_json(service_control("/api/services"))
            return
        self.serve_static()

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        if self.path in ("/api/agent/command", "/api/agent/transcript"):
            self.send_agent_command()
            return
        if self.path.startswith("/api/services/"):
            result = service_control(self.path, "POST")
            self.send_json(result, 200 if "error" not in result else 500)
            return
        self.send_error(404)

    def send_agent_command(self) -> None:
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://{host}", f"https://{host}"):
            self.send_json({"error": "Send commands from the Control Room page."}, 403)
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json({"error": "Send the command as JSON."}, 415)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        limit = 256_000 if self.path.endswith('/transcript') else 8192
        if not 0 < size <= limit:
            self.send_json({"error": "Enter a command of up to 1,500 characters."}, 400)
            return
        request = Request(
            f"{AGENT_URL}/{'transcript' if self.path.endswith('/transcript') else 'command'}",
            data=self.rfile.read(size), method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=110) as response:
                result, status = json.load(response), response.status
        except HTTPError as error:
            status = error.code
            with error:
                try:
                    result = json.load(error)
                except (OSError, ValueError):
                    result = {"error": "The voice agent could not accept the command."}
        except (OSError, ValueError):
            result, status = {"error": "The voice agent is unavailable or did not reply in time."}, 503
        self.send_json(result, status)

    def serve_static(self) -> None:
        relative = self.path.split("?", 1)[0].lstrip("/") or "index.html"
        candidate = (STATIC_ROOT / relative).resolve()
        if STATIC_ROOT not in candidate.parents and candidate != STATIC_ROOT:
            self.send_error(403)
            return
        if not candidate.is_file():
            self.send_error(404)
            return
        body = candidate.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(candidate.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        print(f"dashboard: {format % args}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"Makers Lab dashboard: http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
