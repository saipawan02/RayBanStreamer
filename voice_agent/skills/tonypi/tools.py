"""TonyPi action tools."""
import os
import time
from threading import Event, Lock
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

import paramiko
from workflow import ToolFailure

ACTION_NAMES = {
    "forward": "go_forward",
    "forward_step": "go_forward_one_step",
    "backward": "back_fast",
    "turn_left": "turn_left",
    "turn_right": "turn_right",
    "stand": "stand",
    "wave": "wave",
}
MOVING = {"forward", "backward", "turn_left", "turn_right"}
TURNS = {"turn_left", "turn_right"}
# The Pi acknowledges before running the action file. Leave time for the frames and dispatch.
TURN_SECONDS = 1.1
STAND_SECONDS = 0.6
FORWARD_STEP_SECONDS = 1.3
START_COMMAND = "cd ~/wtlite && ./strt.sh"
RESTART_STREAM_COMMAND = (
    "cd ~/wtlite && "
    "(pkill -f '^python3 custom_stream.py$' || true) && "
    "(pkill -f '^python3 teleop.py$' || true) && "
    "./strt.sh"
)
START_HEAD_HAND_COMMAND = (
    "cd ~/wtlite && nohup python3 hand_head_server_3.py "
    ">> /tmp/tonypi-hand-head.log 2>&1 < /dev/null &"
)
CONNECTION_CHECK_SECONDS = 15 * 60


class TonyPiTools:
    """The only path from model output to the robot's action HTTP service."""

    def __init__(
        self, host: str, *, dry_run: bool = False, pulse_seconds: float = 0.8,
        password: str | None = None, head_hand_port: int = 8084,
    ):
        self.host = host
        self.dry_run = dry_run
        self.pulse_seconds = pulse_seconds
        self.password = password
        self.head_hand_port = head_hand_port
        self.connected = False
        self.last_connection_check: float | None = None
        self._action_lock = Lock()
        self.ssh: paramiko.SSHClient | None = None

    def _action_available(self) -> bool:
        try:
            with urlopen(f"http://{self.host}:8082/", timeout=2) as response:
                return response.status == 404
        except HTTPError as error:
            return error.code == 404
        except (OSError, URLError):
            return False

    def _head_hand_available(self) -> bool:
        try:
            with urlopen(f"http://{self.host}:{self.head_hand_port}/status", timeout=2) as response:
                return response.status == 200
        except (OSError, HTTPError, URLError):
            return False

    def _camera_available(self) -> bool:
        try:
            with urlopen(f"http://{self.host}:8081/stream", timeout=2) as response:
                return response.status == 200 and bool(response.read1(1))
        except (OSError, HTTPError, URLError):
            return False

    def _open_ssh(self) -> None:
        client = paramiko.SSHClient()
        client.load_system_host_keys()
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        try:
            client.connect(
                self.host, username="pi",
                password=self.password if self.password is not None else os.environ.get("TONYPI_SSH_PASSWORD"),
                timeout=5, auth_timeout=5, banner_timeout=5,
            )
        except Exception:
            client.close()
            raise
        self.ssh = client

    def _start_service(self, command: str, available: Callable[[], bool]) -> bool:
        assert self.ssh is not None
        _, stdout, _ = self.ssh.exec_command(command, timeout=12)
        for _ in range(20):
            if available():
                return True
            if stdout.channel.exit_status_ready() and stdout.channel.recv_exit_status() != 0:
                return False
            time.sleep(0.5)
        return False

    def _close_ssh(self) -> None:
        if self.ssh is not None:
            self.ssh.close()
            self.ssh = None

    def connect_tonypi(self) -> str:
        now = time.monotonic()
        if (self.connected and self.last_connection_check is not None
                and now - self.last_connection_check < CONNECTION_CHECK_SECONDS):
            return "TonyPi is already connected."
        if self.dry_run:
            self.connected = True
            self.last_connection_check = now
            return "Connected to TonyPi."
        action_ready = self._action_available()
        head_hand_ready = self._head_hand_available()
        if self.connected and action_ready and head_hand_ready:
            self.last_connection_check = time.monotonic()
            return "TonyPi is already connected."
        self.connected = False
        self.last_connection_check = None
        self._close_ssh()
        try:
            self._open_ssh()
            if not action_ready and not self._start_service(START_COMMAND, self._action_available):
                self._close_ssh()
                return ToolFailure("I connected to TonyPi, but its control service did not start.")
            if not head_hand_ready and not self._start_service(
                START_HEAD_HAND_COMMAND, self._head_hand_available,
            ):
                self._close_ssh()
                return ToolFailure(
                    "I connected to TonyPi, but its head and hand service did not start."
                )
        except (OSError, paramiko.SSHException):
            self._close_ssh()
            return ToolFailure("I could not connect to TonyPi over SSH. Check its power and login.")
        self.connected = True
        self.last_connection_check = time.monotonic()
        return "Connected to TonyPi."

    def recover_camera_stream(self) -> bool:
        """Reconnect over SSH and restart the action and camera services on a failed frame."""
        if self.dry_run:
            return False
        self.connected = False
        self.last_connection_check = None
        self._close_ssh()
        try:
            self._open_ssh()
            if not self._start_service(
                RESTART_STREAM_COMMAND,
                lambda: self._action_available() and self._camera_available(),
            ):
                self._close_ssh()
                return False
            if not self._head_hand_available() and not self._start_service(
                START_HEAD_HAND_COMMAND, self._head_hand_available,
            ):
                self._close_ssh()
                return False
        except (OSError, paramiko.SSHException):
            self._close_ssh()
            return False
        self.connected = True
        self.last_connection_check = time.monotonic()
        return True

    def disconnect_tonypi(self) -> str:
        if not self.connected:
            return "No robot is connected. Please connect to TonyPi first."
        try:
            with self._action_lock:
                self._send_action("stand")
        except (OSError, HTTPError, URLError):
            pass
        self.connected = False
        self.last_connection_check = None
        self._close_ssh()
        return "Disconnected from TonyPi."

    def reset(self) -> None:
        if self.connected:
            self.disconnect_tonypi()
        else:
            self._close_ssh()

    def robot_status(self) -> str:
        return (
            "TonyPi is connected."
            if self.connected
            else "No robot is connected. Please connect to TonyPi first."
        )

    def _send_action(self, action: str) -> None:
        if action not in ACTION_NAMES:
            raise ValueError("Action is not allowlisted")
        if self.dry_run:
            print(f"DRY RUN TonyPi action: {ACTION_NAMES[action]}", flush=True)
            return
        url = f"http://{self.host}:8082/action/{ACTION_NAMES[action]}"
        with urlopen(url, timeout=3) as response:
            if response.status >= 400:
                raise OSError(f"TonyPi returned HTTP {response.status}")

    def robot_action(
        self, action: str, *, cancel: Event | None = None, pulse_seconds: float | None = None,
    ) -> str:
        if not self.connected:
            return ToolFailure("No robot is connected. Please connect to TonyPi first.")
        if not isinstance(action, str) or action not in ACTION_NAMES:
            return ToolFailure("That TonyPi action is not available.")
        if cancel is None:
            cancel = Event()
        pulse = self.pulse_seconds if pulse_seconds is None else min(pulse_seconds, self.pulse_seconds)
        attempted = False
        try:
            try:
                with self._action_lock:
                    if cancel.is_set():
                        return ToolFailure("Workflow stopped.")
                    attempted = True
                    self._send_action(action)
                if action == "forward_step":
                    cancel.wait(FORWARD_STEP_SECONDS)
                elif action in TURNS:
                    cancel.wait(max(TURN_SECONDS, pulse))
                elif action in MOVING:
                    cancel.wait(pulse)
            finally:
                if attempted and action in MOVING:
                    with self._action_lock:
                        self._send_action("stand")
            if action in TURNS:
                cancel.wait(STAND_SECONDS)
        except (OSError, HTTPError, URLError):
            self.connected = False
            self.last_connection_check = None
            self._close_ssh()
            return ToolFailure("TonyPi did not confirm the action. Check the robot before reconnecting.")
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        phrases = {
            "forward": "TonyPi accepted a forward movement command and a stop command.",
            "forward_step": "TonyPi accepted one forward-step command.",
            "backward": "TonyPi accepted a backward movement command and a stop command.",
            "turn_left": "TonyPi accepted a left turn command and a stop command.",
            "turn_right": "TonyPi accepted a right turn command and a stop command.",
            "stand": "TonyPi is standing still.",
            "wave": "TonyPi is waving.",
        }
        return phrases[action]
