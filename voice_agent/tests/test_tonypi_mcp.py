"""Exercise the real MCP server over stdio with robot HTTP calls replaced."""

import io
import importlib
import json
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
    if url == 'http://127.0.0.1:8083/head' and payload in (
        {'pan': 1500, 'tilt': 1700}, {'pan': 1700, 'tilt': 1500},
    ):
        return {'ok': True, 'data': {'ok': True}}
    if url == 'http://127.0.0.1:8084/hand' and payload == {'left_hand': 250, 'duration': 300}:
        return {'ok': True, 'data': {'ok': True}}
    if url == 'http://127.0.0.1:8084/hand' and payload == {'left_elbow': 320, 'duration': 1000}:
        return {'ok': True, 'data': {'joints': {'left_elbow': {'id': 6, 'target': 320}}}}
    if url == 'http://127.0.0.1:8084/hand' and payload == {
        'servos': {'8': 373, '16': 630}, 'duration': 1000,
    }:
        return {'ok': True, 'data': {'joints': {
            'left_shoulder_roll': {'id': 8, 'target': 373},
            'right_shoulder_roll': {'id': 16, 'target': 630},
        }}}
    if url == 'http://127.0.0.1:8084/hand' and payload == {
        'servos': {'15': 175, '16': 630}, 'duration': 1000,
    }:
        return {'ok': True, 'data': {'joints': {
            'right_shoulder_pitch': {'id': 15, 'target': 175},
            'right_shoulder_roll': {'id': 16, 'target': 630},
        }}}
    if url == 'http://127.0.0.1:8084/hand' and payload == {
        'servos': {'15': 175, '16': 448}, 'duration': 1000,
    }:
        return {'ok': True, 'data': {'joints': {
            'right_shoulder_pitch': {'id': 15, 'target': 175},
            'right_shoulder_roll': {'id': 16, 'target': 448},
        }}}
    if url == 'http://127.0.0.1:8084/hand' and payload == {
        'servos': {'7': 840, '8': 750, '15': 175, '16': 267},
        'left_elbow': 570, 'right_elbow': 485, 'duration': 1000,
    }:
        targets = {6: 570, 7: 840, 8: 750, 14: 485, 15: 175, 16: 267}
        return {'ok': True, 'data': {'joints': {
            str(servo): {'id': servo, 'target': pulse} for servo, pulse in targets.items()
        }}}
    if url == 'http://127.0.0.1:8084/hand' and payload == {
        'servos': {'15': 97}, 'duration': 1000,
    }:
        return {'ok': True, 'data': {'joints': {
            'right_shoulder_pitch': {'id': 15, 'min': 100, 'max': 900, 'target': 100},
        }}}
    if url == 'http://127.0.0.1:8084/hand' and payload == {
        'servos': {'7': 900, '8': 400, '15': 100, '16': 600},
        'left_elbow': 550, 'right_elbow': 450, 'duration': 1000,
    }:
        targets = {6: 550, 7: 900, 8: 400, 14: 450, 15: 100, 16: 600}
        return {'ok': True, 'data': {'joints': {
            str(servo): {'id': servo, 'target': pulse} for servo, pulse in targets.items()
        }}}
    return {'ok': True, 'data': {'ok': False}}
server._request_json = fake_request
server.mcp.run()
"""


class TonyPiMCPTests(unittest.TestCase):
    def setUp(self):
        repo = Path(__file__).resolve().parents[2]
        client = LocalMCPClient(StdioServerParameters(
            command=sys.executable, args=["-c", ROBOT_STUB, str(repo)],
            env={
                "TONYPI_HOST": "127.0.0.1", "TONYPI_HEAD_PORT": "8083",
                "TONYPI_HH_PORT": "8084",
            },
        ))
        self.upper = TonyPiUpperBody(client)
        self.addCleanup(self.upper.close)

    def test_robot_error_is_reported_over_stdio(self):
        self.assertIsInstance(self.upper.execute(
            "tonypi_set_gripper", {"hand": "right", "state": "open"}, Event(),
        ), ToolFailure)

    def test_mcp_head_rejects_out_of_range_targets_before_http(self):
        repo = Path(__file__).resolve().parents[2]
        with patch.object(sys, "path", [str(repo), *sys.path]):
            mcp_module = importlib.import_module("tonypi_mcp")
        with patch.object(mcp_module, "_request_json") as request:
            self.assertFalse(mcp_module.move_head(999, 1500)["ok"])
            self.assertFalse(mcp_module.move_head(1500, 2001)["ok"])
            request.assert_not_called()

    def test_head_and_gripper_use_separate_endpoints(self):
        self.assertIn("accepted", self.upper.execute(
            "tonypi_set_head", {"pan": 1700, "tilt": 1500}, Event(),
        ))
        self.assertIn("accepted", self.upper.execute(
            "tonypi_set_gripper", {"hand": "left", "state": "open"}, Event(),
        ))

    def test_absolute_head_pulses_reach_head_endpoint_and_validate_range(self):
        robot = TonyPiSkill("127.0.0.1", dry_run=True, upper_body=self.upper)
        self.assertIn("tonypi_set_head", {tool["name"] for tool in robot.tool_schemas})
        self.assertNotIn("tonypi_look", {tool["name"] for tool in robot.tool_schemas})
        self.assertIsInstance(robot.execute(
            "tonypi_set_head", {"pan": 1500, "tilt": 1700},
        ), ToolFailure)
        robot.tools.connected = True
        self.assertIn("accepted", robot.execute(
            "tonypi_set_head", {"pan": 1500, "tilt": 1700},
        ))
        for bad in (
            {"pan": 999, "tilt": 1500},
            {"pan": 1500, "tilt": 2001},
            {"pan": True, "tilt": 1500},
            {"pan": 1500.0, "tilt": 1500},
        ):
            self.assertIsInstance(self.upper.execute(
                "tonypi_set_head", bad, Event(),
            ), ToolFailure)

    def test_head_result_reaches_graph_before_cast(self):
        robot = TonyPiSkill("192.0.2.30", dry_run=True, upper_body=self.upper)
        projector = CastProjectorSkill(dry_run=True)
        router = Mock()
        router.route.side_effect = [
            {"name": "tonypi_set_head", "arguments": {"pan": 1700, "tilt": 1500},
             "id": "look-1", "history": []},
            {"name": "start_cast_projector", "arguments": {"source": "TonyPi camera"},
             "id": "cast-1", "history": []},
            {"answer": "Head command accepted and cast simulated."},
        ]
        agent = agent_module.VoiceAgent(router, [robot, projector], feedback=False)
        with patch.object(agent_module, "get_json", return_value={}), \
             patch.object(agent_module, "record_event"):
            robot.start()
            result = agent.handle_transcript("Hey Glasses, turn TonyPi's head left, then cast its camera")
        self.assertEqual(result, "Head command accepted and cast simulated.")
        steps = router.route.call_args_list[1].kwargs["history"]
        self.assertEqual(steps[-1]["call_id"], "look-1")
        self.assertIn("set head pan to 1700", steps[-1]["result"][0]["text"])
        result_step = router.route.call_args_list[2].kwargs["history"][-1]
        self.assertIn("Dry run: would cast", result_step["result"][0]["text"])

    def test_voice_arm_commands_resolve_presets_and_explicit_pulses(self):
        robot = TonyPiSkill("192.0.2.30", dry_run=True, upper_body=self.upper)
        name = "tonypi_move_arms"
        elbow = {"positions": [{"joint": "left_elbow", "target": 320}]}
        self.assertIn(name, {tool["name"] for tool in robot.tool_schemas})
        self.assertIsInstance(robot.execute(name, elbow), ToolFailure)
        robot.start()
        self.assertIn('"left_elbow": 320', robot.execute(name, elbow))
        self.assertIn('"left_elbow": 320', robot.execute(name, {
            "positions": [{"servo_id": 6, "target": 320}],
        }))
        result = robot.execute(name, {"positions": [
            {"joint": "left_shoulder_fwd", "target": "forward"},
            {"joint": "right_shoulder_fwd", "target": "forward"},
        ]})
        self.assertIn('"left_shoulder_fwd": 373', result)
        self.assertIn('"right_shoulder_fwd": 630', result)
        self.assertIn('"right_shoulder_fwd": 630', robot.execute(name, {"positions": [
            {"joint": "right_shoulder_side", "target": "center"},
            {"joint": "right_shoulder_fwd", "target": "forward"},
        ]}))
        halfway = {"start": "center", "end": "forward", "fraction": 0.5}
        self.assertIn('"right_shoulder_fwd": 448', robot.execute(name, {"positions": [
            {"joint": "right_shoulder_side", "target": "center"},
            {"joint": "right_shoulder_fwd", "target": halfway},
        ]}))
        neutral = robot.execute(name, {"positions": [
            {"joint": f"{side}_{joint}", "target": "center"}
            for side in ("left", "right") for joint in ("shoulder_side", "shoulder_fwd", "elbow")
        ]})
        self.assertIn('"left_elbow": 570', neutral)
        self.assertIn('"right_elbow": 485', neutral)
        result = robot.execute(name, {"positions": [
            {"joint": "right_shoulder_side", "target": "in"},
        ]})
        self.assertIn('"right_shoulder_side": 100', result)
        for target in (319, 701, True, "320", "forward"):
            result = robot.execute(name, {"positions": [{"joint": "left_elbow", "target": target}]})
            self.assertIsInstance(result, ToolFailure)
        for positions in (
            [{"servo_id": 6, "target": 319}],
            [{"servo_id": 2, "target": 320}],
            [{"servo_id": 6, "target": halfway}],
            [{"servo_id": 16, "target": {**halfway, "fraction": 1.1}}],
            [{"joint": "left_elbow", "servo_id": 6, "target": 320}],
            [{"joint": "left_elbow", "target": 320}, {"servo_id": 6, "target": 320}],
        ):
            self.assertIsInstance(robot.execute(name, {"positions": positions}), ToolFailure)

    def test_motion_requires_connection_and_respects_preexisting_cancel(self):
        upper = Mock()
        robot = TonyPiSkill("192.0.2.30", dry_run=True, upper_body=upper)
        result = robot.execute("tonypi_set_head", {"pan": 1700, "tilt": 1500})
        self.assertIsInstance(result, ToolFailure)
        robot.start()
        cancel = Event()
        cancel.set()
        result = robot.execute_step("tonypi_set_head", {"pan": 1700, "tilt": 1500}, cancel)
        self.assertIsInstance(result, ToolFailure)
        upper.execute.assert_not_called()

    def test_gemini_batch_runs_hands_up_then_head_turn(self):
        robot = TonyPiSkill("192.0.2.30", dry_run=True, upper_body=self.upper)
        router = agent_module.GeminiRouter("test-key", "test-model")
        voice = agent_module.VoiceAgent(router, [robot], feedback=False)
        calls = [
            {"type": "function_call", "name": "tonypi_move_arms", "id": "arms", "arguments": {
                "positions": [
                    {"joint": f"{side}_{joint}", "target": "up"}
                    for side in ("left", "right")
                    for joint in ("shoulder_side", "shoulder_fwd", "elbow")
                ],
            }},
            {"type": "function_call", "name": "tonypi_set_head", "id": "head",
             "arguments": {"pan": 1700, "tilt": 1500}},
        ]
        summary = {"type": "model_output", "content": [{"type": "text", "text": "Both commands accepted."}]}
        robot.start()
        with patch.object(agent_module, "get_json", return_value={}), \
             patch.object(agent_module, "record_event") as events, \
             patch.object(agent_module, "urlopen") as open_url:
            open_url.return_value.__enter__.side_effect = [
                io.BytesIO(json.dumps({"steps": steps}).encode()) for steps in (calls, [summary])
            ]
            reply = voice.handle_transcript(
                "Hey Glasses, TonyPi, raise both hands and turn your head left")
            self.assertEqual(open_url.call_count, 2)
            prompt = json.loads(open_url.call_args_list[0].args[0].data)["system_instruction"]
            history = json.loads(open_url.call_args.args[0].data)["input"]
        self.assertEqual(reply, "Both commands accepted.")
        self.assertIn(
            "left_shoulder_fwd | 8 | raises or lowers the arm in front of the torso | 350–850",
            prompt,
        )
        self.assertIn("| 2 | Pans the head left or right | 1000–2000 |", prompt)
        self.assertEqual(history[1:3], calls)
        self.assertEqual([item["call_id"] for item in history[3:]], ["arms", "head"])
        self.assertIn("accepted these arm pulse targets", history[3]["result"][0]["text"])
        self.assertIn("accepted the request to set head pan to 1700", history[4]["result"][0]["text"])
        steps = [args[1]["tool"] for args, _ in events.call_args_list if args[0] == "workflow_step"]
        self.assertEqual(steps, ["tonypi_move_arms", "tonypi_set_head"])
