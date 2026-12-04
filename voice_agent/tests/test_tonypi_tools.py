"""TonyPi SSH session and service startup behavior."""

import unittest
from unittest.mock import Mock, patch

from skills.tonypi.tools import START_COMMAND, TonyPiTools


class TonyPiConnectionTests(unittest.TestCase):
    def setUp(self):
        self.tools = TonyPiTools("192.168.1.9")
        self.ssh = Mock()
        self.ssh.exec_command.return_value = (None, Mock(channel=Mock()), None)

    def test_connect_starts_service_and_disconnect_closes_ssh(self):
        with patch.object(self.tools, "_open_ssh", side_effect=lambda: setattr(self.tools, "ssh", self.ssh)), \
             patch.object(self.tools, "_control_available", side_effect=[False, True]), \
             patch.object(self.tools, "_send_action") as send:
            self.assertEqual(self.tools.connect_tonypi(), "Connected to TonyPi.")
            self.ssh.exec_command.assert_called_once_with(START_COMMAND, timeout=12)
            self.assertTrue(self.tools.connected)
            self.assertEqual(self.tools.disconnect_tonypi(), "Disconnected from TonyPi.")
            send.assert_called_once_with("stand")
            self.ssh.close.assert_called_once()
            self.assertFalse(self.tools.connected)

    def test_failed_service_start_closes_ssh_and_keeps_robot_disconnected(self):
        with patch.object(self.tools, "_open_ssh", side_effect=lambda: setattr(self.tools, "ssh", self.ssh)), \
             patch.object(self.tools, "_control_available", return_value=False), \
             patch.object(self.tools, "_start_service", return_value=False):
            self.assertIn("did not start", self.tools.connect_tonypi())
        self.ssh.close.assert_called_once()
        self.assertFalse(self.tools.connected)

    def test_ssh_login_uses_local_credential_and_known_host(self):
        with patch("skills.tonypi.tools.paramiko.SSHClient", return_value=self.ssh), \
             patch.dict("os.environ", {"TONYPI_SSH_PASSWORD": "test-password"}):
            self.tools._open_ssh()
        self.ssh.load_system_host_keys.assert_called_once_with()
        self.ssh.connect.assert_called_once_with(
            "192.168.1.9", username="pi", password="test-password",
            timeout=5, auth_timeout=5, banner_timeout=5,
        )
        self.tools._close_ssh()
        self.ssh.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
