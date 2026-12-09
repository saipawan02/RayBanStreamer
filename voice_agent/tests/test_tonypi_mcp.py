"""Exercise the real MCP server over stdio with robot HTTP calls replaced."""

import sys
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from mcp import StdioServerParameters

import agent as agent_module
from skills.cast_projector.skill import CastProjectorSkill
from skills.mcp_client import LocalMCPClient
from skills.tonypi.skill import TonyPiSkill
from skills.tonypi.upper_body import TonyPiUpperBody
from workflow import ToolFailure


ROBOT_STUB = """
import sys
sys.path.insert(0, sys.argv[1])
import tonypi_mcp as server
def fake_request(url, payload=None, timeout=5):
    if url.endswith('/status'):
        return {'ok': True, 'data': {'pan': 1500, 'tilt': 1500}}
    if url.endswith('/head') and payload == {'d_pan': 5.0}:
        return {'ok': True, 'data': {'ok': True}}
    return {'ok': True, 'data': {'ok': False}}
server._request_json = fake_request
server.mcp.run()
"""


class TonyPiMCPTests(unittest.TestCase):
    def setUp(self):
        repo = Path(__file__).resolve().parents[2]
        client = LocalMCPClient(StdioServerParameters(
            command=sys.executable, args=["-c", ROBOT_STUB, str(repo)],
            env={"TONYPI_IP": "127.0.0.1"},
        ))
        self.upper = TonyPiUpperBody(client)
        self.addCleanup(self.upper.close)

    def test_status_and_robot_error_over_same_stdio_session(self):
        status = self.upper.execute("tonypi_get_actuator_status", {}, Event())
        self.assertIn('"pan": 1500', status)
        self.assertIsInstance(self.upper.execute(
            "tonypi_set_gripper", {"hand": "right", "state": "open"}, Event(),
        ), ToolFailure)

    def test_head_result_reaches_graph_before_cast(self):
        robot = TonyPiSkill("192.0.2.30", dry_run=True, upper_body=self.upper)
        projector = CastProjectorSkill(dry_run=True)
        router = Mock()
        router.route.side_effect = [
            {"name": "tonypi_look", "arguments": {"direction": "left"},
             "id": "look-1", "history": []},
            {"name": "start_cast_projector", "arguments": {"source": "TonyPi camera"},
             "id": "cast-1", "history": []},
            {"answer": "Head command accepted and cast simulated."},
        ]
        agent = agent_module.VoiceAgent(router, [robot, projector], feedback=False)
        with patch.object(agent_module, "get_json", return_value={}), \
             patch.object(agent_module, "record_event"):
            agent.handle_transcript("Hey Glasses, connect Tony Pie")
            result = agent.handle_transcript("Hey Glasses, turn TonyPi's head left, then cast its camera")
        self.assertEqual(result, "Head command accepted and cast simulated.")
        steps = router.route.call_args_list[1].kwargs["history"]
        self.assertEqual(steps[-1]["call_id"], "look-1")
        self.assertIn("accepted the request to look left", steps[-1]["result"][0]["text"])
        result_step = router.route.call_args_list[2].kwargs["history"][-1]
        self.assertIn("Dry run: would cast", result_step["result"][0]["text"])

    def test_motion_requires_connection_and_respects_preexisting_cancel(self):
        upper = Mock()
        robot = TonyPiSkill("192.0.2.30", dry_run=True, upper_body=upper)
        result = robot.execute("tonypi_look", {"direction": "left"})
        self.assertIsInstance(result, ToolFailure)
        robot.start()
        cancel = Event()
        cancel.set()
        result = robot.execute_step("tonypi_look", {"direction": "left"}, cancel)
        self.assertIsInstance(result, ToolFailure)
        upper.execute.assert_not_called()
