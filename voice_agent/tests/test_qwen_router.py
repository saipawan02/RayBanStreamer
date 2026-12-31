import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent import QwenRouter


def skill(name, tool_name):
    return SimpleNamespace(
        identifier=name,
        description=f"{name} device",
        target_aliases=(name,),
        instructions=f"Instructions for {name}",
        tool_schemas=[{
            "type": "function", "name": tool_name, "description": tool_name,
            "parameters": {"type": "object", "properties": {}},
        }],
        stream_resources=(),
    )


class QwenLazyRoutingTests(unittest.TestCase):
    def setUp(self):
        self.router = QwenRouter("http://localhost:8010/v1/chat/completions", "qwen-test")
        self.skills = [skill("tonypi", "tonypi_call_tool"), skill("rospug", "rospug_call_tool")]

    def test_conversation_skips_full_skill_catalog_and_tools(self):
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"conversation","answer":"Hello!"}'},
        ]) as complete:
            result = self.router.route("hi", self.skills, connected=None, frame=None,
                                      glasses_available=False)
        self.assertEqual(result, {"answer": "Hello!"})
        self.assertEqual(complete.call_count, 1)
        scope_payload = complete.call_args.args[0]
        self.assertEqual(scope_payload["max_tokens"], 128)

    def test_skill_request_loads_only_selected_skill(self):
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"skill","skill":"tonypi"}'},
            {"tool_calls": [{
                "id": "call-1", "function": {
                    "name": "tonypi_call_tool", "arguments": "{}",
                },
            }]},
        ]) as complete:
            result = self.router.route("TonyPi status", self.skills, connected=None,
                                      frame=None, glasses_available=False)
        self.assertEqual(result["name"], "tonypi_call_tool")
        final_payload = complete.call_args_list[1].args[0]
        self.assertEqual([tool["function"]["name"] for tool in final_payload["tools"]],
                         ["tonypi_call_tool"])
        self.assertIn("Instructions for tonypi", final_payload["messages"][0]["content"])
        self.assertNotIn("Instructions for rospug", final_payload["messages"][0]["content"])
        self.assertEqual(final_payload["max_tokens"], 512)
        self.assertEqual(final_payload["tool_choice"], "required")

    def test_tool_call_keeps_user_facing_progress(self):
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"skill","skill":"tonypi"}'},
            {"content": "I'll check TonyPi's status.", "tool_calls": [{
                "id": "call-1", "function": {
                    "name": "tonypi_call_tool", "arguments": "{}",
                },
            }]},
        ]):
            decision = self.router.route("TonyPi status", self.skills, connected=None,
                                         frame=None, glasses_available=False)
        self.assertEqual(decision["progress"], "I'll check TonyPi's status.")
        self.assertEqual(decision["history"][-2]["type"], "model_output")
        self.assertEqual(decision["history"][-1]["type"], "function_call")
        history = [*decision["history"], {
            "type": "function_result", "name": "tonypi_call_tool", "call_id": "call-1",
            "result": [{"type": "text", "text": "TonyPi is balancing."}],
        }]
        with patch.object(self.router, "_complete", return_value={"content": "Done."}) as complete:
            self.router.route("TonyPi status", self.skills, connected=None,
                              frame=None, history=history, glasses_available=False)
        assistant = next(message for message in complete.call_args.args[0]["messages"]
                         if message["role"] == "assistant")
        self.assertEqual(assistant["content"], "I'll check TonyPi's status.")
        self.assertEqual(assistant["tool_calls"][0]["function"]["name"], "tonypi_call_tool")

    def test_follow_up_can_answer_after_required_tool_result(self):
        history = [
            {"type": "user_input", "content": [{"type": "text", "text": "TonyPi status"}]},
            {"type": "function_call", "id": "call-1", "name": "tonypi_call_tool",
             "arguments": {"tool_name": "balance_status", "arguments": {}}},
            {"type": "function_result", "call_id": "call-1", "name": "tonypi_call_tool",
             "result": [{"type": "text", "text": "TonyPi is balancing."}]},
        ]
        response = {"content": "TonyPi is balancing."}
        with patch.object(self.router, "_complete", return_value=response) as complete:
            result = self.router.route("TonyPi status", self.skills, connected=None,
                                       frame=None, history=history, glasses_available=False)
        self.assertEqual(result, {"answer": "TonyPi is balancing."})
        self.assertNotIn("tool_choice", complete.call_args.args[0])

    def test_invalid_scope_uses_full_router(self):
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"tony pie"}'},
            {"content": "Thanks for correcting me. That's TonyPi."},
        ]) as complete:
            result = self.router.route("this is a tony pie", self.skills,
                                       connected=None, frame=None, glasses_available=False)
        self.assertEqual(result, {"answer": "Thanks for correcting me. That's TonyPi."})
        final_payload = complete.call_args_list[1].args[0]
        self.assertEqual(len(final_payload["tools"]), 2)

    def test_conversation_does_not_wait_for_photo(self):
        with patch.object(self.router, "_complete", return_value={
            "content": '{"scope":"conversation","answer":"Hello"}'
        }), patch.object(self.router, "_model_image", side_effect=lambda image: image):
            result = self.router.route("hi", self.skills, connected=None, frame=None,
                                       frame_wait=lambda: self.fail("photo was requested"))
        self.assertEqual(result, {"answer": "Hello"})

    def test_named_robot_ignores_visual_scope_and_does_not_request_photo(self):
        self.skills[0].visually_identifiable = True
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"robot_view"}'},
            {"tool_calls": [{"id": "call-1", "function": {
                "name": "tonypi_call_tool", "arguments": "{}",
            }}]},
        ]) as complete:
            result = self.router.route("TonyPi status", self.skills, connected=None,
                                       frame=b"\xff\xd8photo\xff\xd9",
                                       frame_wait=lambda: self.fail("photo requested"))
        self.assertEqual(result["name"], "tonypi_call_tool")
        payload = complete.call_args_list[1].args[0]
        self.assertEqual([tool["function"]["name"] for tool in payload["tools"]],
                         ["tonypi_call_tool"])
        self.assertNotIn("image_url", str(payload["messages"]))

    def test_scope_does_not_classify_the_camera_frame(self):
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"robot_view"}'},
            {"tool_calls": [{"id": "identify-1", "function": {
                "name": "identify_device",
                "arguments": '{"target":"unclear","answer":"Cannot identify it."}',
            }}]},
        ]) as complete, patch.object(self.router, "_model_image", side_effect=lambda x: x):
            self.router.route("which robot is this", self.skills, connected=None,
                              frame=b"\xff\xd8frame\xff\xd9")
        scope_payload = complete.call_args_list[0].args[0]
        self.assertEqual(scope_payload["messages"][-1]["content"], "which robot is this")

    def test_visual_request_waits_for_photo_after_scope(self):
        photo = b"\xff\xd8photo\xff\xd9"
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"glasses_view"}'},
            {"content": "I see a robot."},
        ]) as complete, patch.object(self.router, "_model_image", side_effect=lambda image: image):
            result = self.router.route("what do you see", self.skills, connected=None,
                                       frame=None, frame_wait=lambda: photo)
        self.assertEqual(result, {"answer": "I see a robot."})
        self.assertIn("image_url", str(complete.call_args_list[1].args[0]))

    def test_unnamed_robot_view_keeps_all_visual_candidates(self):
        photo = b"\xff\xd8photo\xff\xd9"
        robots = [skill(name, name + "_tool")
                  for name in ("rospug", "reachy-mini", "tonypi")]
        for robot in robots:
            robot.visually_identifiable = True
            robot.visual_description = f"Reference appearance of {robot.identifier}"
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"robot_view"}'},
            {"tool_calls": [{"id": "identify-1", "function": {
                "name": "identify_device",
                "arguments": '{"target":"reachy-mini","answer":"Reachy Mini."}',
            }}]},
        ]) as complete, patch.object(self.router, "_model_image", side_effect=lambda x: x):
            decision = self.router.route("which robot is this", robots, connected=None,
                                         frame=None, frame_wait=lambda: photo)
        self.assertEqual(decision["name"], "identify_device")
        payload = complete.call_args_list[1].args[0]
        identify = next(t for t in payload["tools"]
                        if t["function"]["name"] == "identify_device")
        self.assertEqual(identify["function"]["parameters"]["properties"]["target"]["enum"],
                         ["rospug", "reachy-mini", "tonypi", "unclear"])
        self.assertEqual([t["function"]["name"] for t in payload["tools"]],
                         ["identify_device"])
        self.assertEqual(payload["tool_choice"], "required")
        self.assertIn("Reference appearance of reachy-mini", payload["messages"][0]["content"])
        self.assertIn("image_url", str(payload["messages"][-1]["content"]))

    def test_general_view_scope_retains_visual_robot_tools(self):
        robots = [skill(name, name + "_tool")
                  for name in ("rospug", "reachy-mini", "tonypi")]
        for robot in robots:
            robot.visually_identifiable = True
            robot.visual_description = robot.identifier + " appearance"
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"glasses_view"}'},
            {"tool_calls": [{"id": "identify-1", "function": {
                "name": "identify_device",
                "arguments": '{"target":"rospug","answer":"RoSPug is visible."}',
            }}]},
        ]) as complete, patch.object(self.router, "_model_image", side_effect=lambda x: x):
            decision = self.router.route("what is the status of this robot", robots,
                                         connected=None, frame=b"\xff\xd8frame\xff\xd9")
        self.assertEqual(decision["name"], "identify_device")
        payload = complete.call_args_list[1].args[0]
        self.assertIn("rospug appearance", payload["messages"][0]["content"])
        self.assertIn("identify_device", [t["function"]["name"] for t in payload["tools"]])
        self.assertIn("image_url", str(payload["messages"][-1]["content"]))

    def test_unnamed_robot_view_sends_labeled_reference_images(self):
        robot = skill("reachy-mini", "reachy_mini_status")
        robot.visually_identifiable = True
        robot.visual_reference = "reachy_mini"
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "reachy_mini.jpg").write_bytes(b"\xff\xd8reference\xff\xd9")
            with patch("vision_references.REFERENCE_DIR", Path(directory)), \
                 patch.object(self.router, "_model_image", side_effect=lambda x: x), \
                 patch.object(self.router, "_complete", side_effect=[
                     {"content": '{"scope":"robot_view"}'}, {"content": "Reachy Mini."},
                 ]) as complete:
                self.router.route("which robot is this", [robot, skill("other", "other_tool")],
                                  connected=None, frame=b"\xff\xd8live\xff\xd9")
        parts = complete.call_args_list[1].args[0]["messages"][-1]["content"]
        self.assertEqual(parts[0]["text"], "which robot is this")
        self.assertEqual(parts[1]["text"], "Current glasses frame to identify:")
        self.assertEqual(parts[3]["text"], "Labeled reference image of reachy-mini:")
        self.assertIn("image_url", parts[4])
