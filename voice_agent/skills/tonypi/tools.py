"""TonyPi action tools."""
import os
import socket
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

import paramiko

ACTION_NAMES = {"forward": "go_forward", "backward": "back_fast", "turn_left": "turn_left", "turn_right": "turn_right", "stand": "stand", "wave": "wave"}
MOVING = {"forward", "backward", "turn_left", "turn_right"}
START_COMMAND = "cd ~/wtlite && ./strt.sh"


class TonyPiTools:
    """The only path from model output to the robot's action HTTP service."""

    def __init__(self, host: str, *, dry_run: bool = False, pulse_seconds: float = 0.8):
        self.host = host
        self.dry_run = dry_run
        self.pulse_seconds = pulse_seconds
        self.connected = False
        self.ssh: paramiko.SSHClient | None = None

    def _control_available(self) -> bool:
        try:
            with socket.create_connection((self.host, 8082), timeout=2):
                return True
        except OSError:
            return False

    def _open_ssh(self) -> None:
        client = paramiko.SSHClient()
        client.load_system_host_keys()
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        try:
            client.connect(
                self.host, username="pi", password=os.environ.get("TONYPI_SSH_PASSWORD"),
                timeout=5, auth_timeout=5, banner_timeout=5,
            )
        except Exception:
            client.close()
            raise
        self.ssh = client

    def _start_service(self) -> bool:
        assert self.ssh is not None
        _, stdout, _ = self.ssh.exec_command(START_COMMAND, timeout=12)
        for _ in range(20):
            if self._control_available():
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
        if self.connected:
            return "TonyPi is already connected."
        if not self.dry_run:
            try:
                self._open_ssh()
                if not self._control_available() and not self._start_service():
                    self._close_ssh()
                    return "I connected to TonyPi, but its control service did not start."
            except (OSError, paramiko.SSHException):
                self._close_ssh()
                return "I could not connect to TonyPi over SSH. Check its power and login."
        self.connected = True
        return "Connected to TonyPi."

    def disconnect_tonypi(self) -> str:
        if not self.connected:
            return "No robot is connected. Please connect to TonyPi first."
        try:
            self._send_action("stand")
        except (OSError, HTTPError, URLError):
            pass
        self.connected = False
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

    def robot_action(self, action: str) -> str:
        if not self.connected:
            return "No robot is connected. Please connect to TonyPi first."
        if not isinstance(action, str) or action not in ACTION_NAMES:
            return "That TonyPi action is not available."
        try:
            if action in MOVING:
                try:
                    self._send_action(action)
                    time.sleep(self.pulse_seconds)
                finally:
                    self._send_action("stand")
            else:
                self._send_action(action)
        except (OSError, HTTPError, URLError):
            self.connected = False
            self._close_ssh()
            return "TonyPi did not respond. Please reconnect to the robot."
        phrases = {
            "forward": "Moved TonyPi forward and stopped.",
            "backward": "Moved TonyPi backward and stopped.",
            "turn_left": "Turned TonyPi left and stopped.",
            "turn_right": "Turned TonyPi right and stopped.",
            "stand": "TonyPi is standing still.",
            "wave": "TonyPi is waving.",
        }
        return phrases[action]
