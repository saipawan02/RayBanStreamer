"""Local Windows process control for the Chrome Cast projector helper."""
from __future__ import annotations

import subprocess
import threading
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

from workflow import ToolFailure

class CastProjectorTools:
    def __init__(self, *, sink_name: str = "DBOD02", dry_run: bool = False):
        self.sink_name = sink_name
        self.dry_run = dry_run
        self.process: subprocess.Popen[str] | None = None
        self.source = ""
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start_cast_projector(self, source: str = "sample") -> str:
        source = source.strip()
        if not source:
            source = "sample"
        with self._lock:
            if self.active:
                return ToolFailure(
                    "A source is already being projected. Stop it before starting "
                    "another source."
                )
            script = Path(__file__).resolve().parents[3] / "project_tools" / "cast-projector.ps1"
            if not script.is_file():
                return ToolFailure("The projector helper is missing from the repository.")
            if source.lower() == "sample":
                source_args = ["-Sample"]
            elif urlparse(source).scheme in {"http", "https"}:
                source_args = ["-Url", source]
            elif urlparse(source).scheme and not Path(source).is_absolute():
                return ToolFailure("Use an http or https page or stream; Chrome cannot play RTSP directly.")
            else:
                source_path = Path(source).expanduser()
                if not source_path.is_file():
                    return ToolFailure(f"The source file was not found: {source}.")
                source_args = ["-FilePath", str(source_path.resolve())]
            if self.dry_run:
                return f"Dry run: would cast {source} to {self.sink_name}."
            try:
                log_dir = Path(tempfile.mkdtemp(prefix="makers-cast-log-"))
                self.log_path = log_dir / "helper.log"
                output = self.log_path.open("w", encoding="utf-8")
                self.process = subprocess.Popen(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(script),
                        "-SinkName",
                        self.sink_name,
                        *source_args,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                output.close()
                self.source = source
            except OSError:
                self.process = None
                return ToolFailure("I could not start the Windows projector helper.")
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            log = self.log_path.read_text(encoding="utf-8", errors="replace")
            if "CAST_READY" in log:
                return f"Chrome started casting {source} to {self.sink_name}."
            if not self.active:
                errors = [line.partition("CAST_ERROR ")[2] for line in log.splitlines()
                          if "CAST_ERROR " in line]
                detail = errors[-1] if errors else "The Chrome helper exited before connecting."
                return ToolFailure(f"Casting failed: {detail}")
            time.sleep(0.25)
        self.stop_cast_projector()
        return ToolFailure(f"Casting did not connect within 45 seconds. Check {self.log_path}.")

    def stop_cast_projector(self) -> str:
        with self._lock:
            process = self.process
            if process is None:
                return "The projector is not active."
            if process.poll() is None:
                try:
                    if process.stdin:
                        process.stdin.write("\n")
                        process.stdin.flush()
                    process.wait(timeout=8)
                except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
                    if process.poll() is None:
                        process.terminate()
            self.process = None
            self.source = ""
        return "Projector cast stopped."

    def cast_projector_status(self) -> str:
        return (
            f"{self.source} is currently being projected."
            if self.active
            else "The projector is not active."
        )
