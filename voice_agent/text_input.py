"""Loopback command input for the Control Room."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread

from agent import VoiceAgent


@contextmanager
def serve_text_commands(agent: VoiceAgent, port: int = 8093):
    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def do_POST(self) -> None:
            if self.path != "/command":
                self.send_error(404)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json({"error": "Send the command as JSON."}, 415)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192:
                    raise ValueError
                body = json.loads(self.rfile.read(length))
            except (OSError, ValueError):
                self.send_json({"error": "Enter a command of up to 1,500 characters."}, 400)
                return
            text = body.get("text") if isinstance(body, dict) else None
            if not isinstance(text, str) or not 0 < len(text.strip()) <= 1500:
                self.send_json({"error": "Enter a command of up to 1,500 characters."}, 400)
                return
            try:
                reply = agent.handle_text(text)
            except ValueError as error:
                self.send_json({"error": str(error)}, 400)
                return
            if reply is None:
                self.send_json({"error": "The agent is busy or just received that command."}, 409)
                return
            self.send_json({"reply": reply})

        def send_json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as error:
        print(f"Control Room text input unavailable on port {port}: {error}", flush=True)
        yield None
        return

    with server:
        thread = Thread(target=server.serve_forever, name="control-room-input", daemon=True)
        thread.start()
        print(f"Control Room text input listening on port {server.server_port}.", flush=True)
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()
