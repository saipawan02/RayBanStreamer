"""Local Windows process control for the Chrome Cast projector helper."""
from __future__ import annotations

import subprocess
import threading
from pathlib import Path


class CastProjectorTools:
    def __init__(self, *, sink_name: str = "DBOD02"):
        self.sink_name = sink_name
        self.process: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start_cast_projector(self) -> str:
        with self._lock:
            if self.active:
                return "The Makers Lab slide is already being projected."
            script = Path(__file__).resolve().parents[3] / "project_tools" / "cast-projector.ps1"
            if not script.is_file():
                return "The projector helper is missing from the repository."
            try:
                self.process = subprocess.Popen(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(script),
                        "-Sample",
                        "-SinkName",
                        self.sink_name,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
            except OSError:
                self.process = None
                return "I could not start the Windows projector helper."
        return "Projecting the Makers Lab welcome slide."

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
        return "Projector cast stopped."

    def cast_projector_status(self) -> str:
        return (
            "The Makers Lab slide is currently being projected."
            if self.active
            else "The projector is not active."
        )
