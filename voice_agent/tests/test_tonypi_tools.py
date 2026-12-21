"""Check the balance-service boundary without moving hardware."""
import base64
import unittest
from threading import Event
from unittest.mock import patch

from skills.tonypi.skill import TonyPiSkill
from workflow import ToolFailure, ToolFramesResult


def reply(text):
    return {"content": [{"type": "text", "text": text}]}


class BalanceTests(unittest.TestCase):
    def setUp(self):
        self.robot = TonyPiSkill("192.0.2.1", dry_run=True)
        self.robot.tools.dry_run = False
        rpc = patch.object(self.robot.tools, "_rpc")
        self.rpc = rpc.start()
        self.addCleanup(rpc.stop)

    def test_removed_and_invalid_calls_never_reach_robot(self):
        for name, args in [("robot_action", {"action": "wave"}), ("connect_tonypi", {}),
                           ("move_head", {"pan": 0, "tilt": 1500}), ("look_around", {"span": 900})]:
            self.assertIsInstance(self.robot.execute(name, args), ToolFailure)
        self.rpc.assert_not_called()

    def test_busy_robot_never_queues_movement(self):
        self.rpc.return_value = reply('{"state":"running","phase":"walk"}')
        self.assertIsInstance(self.robot.execute("do_action", {"name": "wave"}), ToolFailure)
        self.assertEqual(self.rpc.call_count, 1)

    def test_one_wrapper_call_checks_before_and_after_motion(self):
        ready = reply('{"state":"running","phase":"balance"}')
        self.rpc.side_effect = [ready, reply('{"ok":true,"job":{"state":"done"}}'), ready]
        result = self.robot.execute("tonypi_call_tool", {
            "tool_name": "do_action", "arguments": {"name": "wave"},
        })
        self.assertNotIsInstance(result, ToolFailure)
        self.assertIn("Follow-up status", result)
        self.assertEqual([call.args[1]["name"] for call in self.rpc.call_args_list],
                         ["balance_status", "do_action", "balance_status"])

    def test_pending_job_and_lost_status_never_confirm_motion(self):
        ready = reply('{"state":"running","phase":"balance"}')
        for replies in ([ready, reply('{"ok":true,"job":{"state":"queued"}}')],
                        [ready, reply('{"ok":true,"job":{"state":"done"}}'), TimeoutError()]):
            self.rpc.side_effect = replies
            self.robot.begin_workflow()
            result = self.robot.execute("tonypi_call_tool", {
                "tool_name": "do_action", "arguments": {"name": "wave"},
            })
            self.assertIsInstance(result, ToolFailure)
            self.assertEqual(self.robot.action_results, [])

    def test_invalid_nested_arguments_and_async_motion_are_rejected(self):
        for args in ({"direction": "forward", "steps": 100}, {"direction": "forward", "wait": False}):
            self.assertIsInstance(self.robot.execute("tonypi_call_tool", {
                "tool_name": "balanced_move", "arguments": args,
            }), ToolFailure)
        self.rpc.assert_not_called()

    def test_steps_pass_through_and_fall_halts_workflow(self):
        self.rpc.side_effect = [reply('{"state":"running","phase":"balance"}'),
                                reply('{"state":"fall"}')]
        args = {"direction": "forward", "steps": 6}
        self.assertIsInstance(self.robot.execute("balanced_move", args), ToolFailure)
        self.assertEqual(self.rpc.call_args.args[1], {"name": "balanced_move", "arguments": args})

    def test_stop_bypasses_balance_check(self):
        self.rpc.return_value = reply("Stopping")
        self.assertEqual(self.robot.emergency_stop(), "Stopping")
        self.assertEqual(self.rpc.call_count, 1)
        self.assertEqual(self.rpc.call_args.args[1]["name"], "stop_balanced_move")

    def test_cancel_before_dispatch(self):
        cancel = Event()
        cancel.set()
        self.assertIsInstance(self.robot.execute_step("center_head", {}, cancel), ToolFailure)
        self.rpc.assert_not_called()

    def test_sweep_returns_images(self):
        image = {"type": "image", "data": base64.b64encode(b"\xff\xd8jpeg").decode()}
        self.rpc.side_effect = [reply('{"state":"running","phase":"balance"}'),
                                {"content": [image, image]},
                                reply('{"state":"running","phase":"balance"}')]
        result = self.robot.execute("look_around", {"stops": 2})
        self.assertIsInstance(result, ToolFramesResult)
        self.assertEqual(len(result.frames), 2)
