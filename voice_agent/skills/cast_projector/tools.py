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
        self._lock = threading.RLock()

    @property
    def active(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start_cast_projector(self, source: str = "sample") -> str:
        with self._lock:
            return self._start_cast_projector(source)

    def _start_cast_projector(self, source: str, attempts_remaining: int = 3) -> str:
        source = source.strip()
        if not source:
            source = "sample"
        source_label = "default image" if source.lower() == "sample" else source
        with self._lock:
            script = Path(__file__).resolve().parents[3] / "project_tools" / "cast-projector.ps1"
            if not script.is_file():
                return ToolFailure("The projector helper is missing from the repository.")
            if source.lower() == "sample":
                if not Path(__file__).with_name("default_cast.png").is_file():
                    return ToolFailure("The default projector image is missing.")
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
            if self.active:
                stopped = self.stop_cast_projector()
                if isinstance(stopped, ToolFailure):
                    return stopped
            if self.dry_run:
                return f"Dry run: would cast {source_label} to {self.sink_name}."
            try:
                logs_root = Path(__file__).resolve().parents[3] / "logs"
                logs_root.mkdir(parents=True, exist_ok=True)
                log_dir = Path(tempfile.mkdtemp(prefix="cast-", dir=logs_root))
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
                        "-DiscoverySeconds",
                        "20",
                        *source_args,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                output.close()
                self.source = source_label
            except OSError:
                self.process = None
                return ToolFailure("I could not start the Windows projector helper.")
        deadline = time.monotonic() + 75
        while time.monotonic() < deadline:
            log = self.log_path.read_text(encoding="utf-8", errors="replace")
            if "CAST_READY" in log:
                return f"Chrome started casting {source_label} to {self.sink_name}."
            if not self.active:
                errors = [line.partition("CAST_ERROR ")[2] for line in log.splitlines()
                          if "CAST_ERROR " in line]
                detail = errors[-1] if errors else "The Chrome helper exited before connecting."
                if "No Google Cast receivers were discovered" in detail and attempts_remaining > 1:
                    self.process = None
                    self.source = ""
                    return self._start_cast_projector(source, attempts_remaining - 1)
                return ToolFailure(f"Casting failed: {detail}")
            time.sleep(0.25)
        self.stop_cast_projector()
        return ToolFailure(f"Casting did not connect within 75 seconds. Check {self.log_path}.")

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
                        try:
                            process.terminate()
                            process.wait(timeout=3)
                        except (OSError, subprocess.TimeoutExpired):
                            if process.poll() is None:
                                return ToolFailure("The previous projector cast could not be stopped.")
            self.process = None
            self.source = ""
        return "Projector cast stopped."

    def cast_projector_status(self) -> str:
        return (
            f"{self.source} is currently being projected."
            if self.active
            else "The projector is not active."
        )
