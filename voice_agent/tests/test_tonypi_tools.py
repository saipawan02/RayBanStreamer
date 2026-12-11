"""TonyPi SSH session and service startup behavior."""

import unittest
from urllib.error import HTTPError
from unittest.mock import Mock, call, patch

from skills.tonypi.tools import (
    CONNECTION_CHECK_SECONDS, FORWARD_STEP_SECONDS, STAND_SECONDS, START_COMMAND,
    START_HEAD_HAND_COMMAND, RESTART_STREAM_COMMAND, TURN_SECONDS, TonyPiTools,
)


class TonyPiConnectionTests(unittest.TestCase):
    def setUp(self):
        self.tools = TonyPiTools("192.168.1.9")
        self.ssh = Mock()
        self.ssh.exec_command.return_value = (None, Mock(channel=Mock()), None)

    def test_connect_starts_both_services_and_disconnect_closes_ssh(self):
        with patch.object(self.tools, "_open_ssh", side_effect=lambda: setattr(self.tools, "ssh", self.ssh)), \
             patch.object(self.tools, "_action_available", side_effect=[False, True]), \
             patch.object(self.tools, "_head_hand_available", side_effect=[False, True]), \
             patch.object(self.tools, "_send_action") as send:
            self.assertEqual(self.tools.connect_tonypi(), "Connected to TonyPi.")
            self.ssh.exec_command.assert_has_calls([
                call(START_COMMAND, timeout=12),
                call(START_HEAD_HAND_COMMAND, timeout=12),
            ])
            self.assertTrue(self.tools.connected)
            self.assertIsNotNone(self.tools.last_connection_check)
            self.assertEqual(self.tools.disconnect_tonypi(), "Disconnected from TonyPi.")
            send.assert_called_once_with("stand")
            self.ssh.close.assert_called_once()
            self.assertFalse(self.tools.connected)
            self.assertIsNone(self.tools.last_connection_check)

    def test_failed_service_start_closes_ssh_and_keeps_robot_disconnected(self):
        with patch.object(self.tools, "_open_ssh", side_effect=lambda: setattr(self.tools, "ssh", self.ssh)), \
             patch.object(self.tools, "_action_available", return_value=False), \
             patch.object(self.tools, "_head_hand_available", return_value=True), \
             patch.object(self.tools, "_start_service", return_value=False):
            self.assertIn("did not start", self.tools.connect_tonypi())
        self.ssh.close.assert_called_once()
        self.assertFalse(self.tools.connected)

    def test_cached_connection_is_rechecked_only_after_fifteen_minutes(self):
        self.tools.connected = True
        self.tools.last_connection_check = 100.0
        with patch("skills.tonypi.tools.time.monotonic", return_value=100.0 + CONNECTION_CHECK_SECONDS - 1), \
             patch.object(self.tools, "_action_available") as action, \
             patch.object(self.tools, "_head_hand_available") as head_hand:
            self.assertEqual(self.tools.connect_tonypi(), "TonyPi is already connected.")
            action.assert_not_called()
            head_hand.assert_not_called()
        with patch("skills.tonypi.tools.time.monotonic", return_value=100.0 + CONNECTION_CHECK_SECONDS), \
             patch.object(self.tools, "_action_available", return_value=True) as action, \
             patch.object(self.tools, "_head_hand_available", return_value=True) as head_hand, \
             patch.object(self.tools, "_open_ssh") as open_ssh:
            self.assertEqual(self.tools.connect_tonypi(), "TonyPi is already connected.")
            action.assert_called_once_with()
            head_hand.assert_called_once_with()
            open_ssh.assert_not_called()
        self.assertEqual(self.tools.last_connection_check, 100.0 + CONNECTION_CHECK_SECONDS)

    def test_stale_failed_head_hand_check_restarts_service_and_updates_state(self):
        self.tools.connected = True
        self.tools.last_connection_check = 100.0
        self.tools.ssh = self.ssh
        with patch("skills.tonypi.tools.time.monotonic", return_value=100.0 + CONNECTION_CHECK_SECONDS), \
             patch.object(self.tools, "_action_available", return_value=True), \
             patch.object(self.tools, "_head_hand_available", side_effect=[False, True]), \
             patch.object(self.tools, "_open_ssh", side_effect=lambda: setattr(self.tools, "ssh", self.ssh)):
            self.assertEqual(self.tools.connect_tonypi(), "Connected to TonyPi.")
        self.ssh.close.assert_called_once_with()
        self.assertTrue(self.tools.connected)
        self.assertEqual(self.tools.last_connection_check, 100.0 + CONNECTION_CHECK_SECONDS)

    def test_failed_recovery_clears_cached_connection(self):
        self.tools.connected = True
        self.tools.last_connection_check = 100.0
        self.tools.ssh = self.ssh
        with patch("skills.tonypi.tools.time.monotonic", return_value=100.0 + CONNECTION_CHECK_SECONDS), \
             patch.object(self.tools, "_action_available", return_value=True), \
             patch.object(self.tools, "_head_hand_available", return_value=False), \
             patch.object(self.tools, "_open_ssh", side_effect=lambda: setattr(self.tools, "ssh", self.ssh)), \
             patch.object(self.tools, "_start_service", return_value=False):
            self.assertIn("head and hand service did not start", self.tools.connect_tonypi())
        self.assertFalse(self.tools.connected)
        self.assertIsNone(self.tools.last_connection_check)

    def test_http_checks_require_expected_responses(self):
        with patch("skills.tonypi.tools.urlopen", side_effect=HTTPError(
            "http://192.168.1.9:8082/", 404, "Not Found", {}, None,
        )) as request:
            self.assertTrue(self.tools._action_available())
            request.assert_called_once_with("http://192.168.1.9:8082/", timeout=2)
        response = Mock(status=200)
        with patch("skills.tonypi.tools.urlopen") as request:
            request.return_value.__enter__.return_value = response
            self.assertTrue(self.tools._head_hand_available())
            request.assert_called_once_with("http://192.168.1.9:8084/status", timeout=2)

    def test_failed_camera_stream_restarts_launcher_and_reconnects(self):
        with patch.object(self.tools, "_open_ssh", side_effect=lambda: setattr(self.tools, "ssh", self.ssh)), \
             patch.object(self.tools, "_action_available", return_value=True), \
             patch.object(self.tools, "_camera_available", return_value=True), \
             patch.object(self.tools, "_head_hand_available", return_value=True):
            self.assertTrue(self.tools.recover_camera_stream())
        self.ssh.exec_command.assert_called_once_with(RESTART_STREAM_COMMAND, timeout=12)
        self.assertTrue(self.tools.connected)
        self.assertIsNotNone(self.tools.last_connection_check)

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


    def test_discrete_turn_and_forward_step_allow_controller_to_finish(self):
        self.tools.connected = True
        cancel = Mock()
        cancel.is_set.return_value = False
        sequence = Mock()
        sequence.attach_mock(cancel.wait, "wait")
        with patch.object(self.tools, "_send_action", sequence.send):
            self.tools.robot_action("turn_left", cancel=cancel)
            self.tools.robot_action("forward_step", cancel=cancel)
        self.assertEqual(sequence.mock_calls, [
            call.send("turn_left"), call.wait(TURN_SECONDS),
            call.send("stand"), call.wait(STAND_SECONDS),
            call.send("forward_step"), call.wait(FORWARD_STEP_SECONDS),
        ])


if __name__ == "__main__":
    unittest.main()
