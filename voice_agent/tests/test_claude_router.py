"""Claude provider selection and Messages API translation."""

import io
import json
import unittest
from unittest.mock import patch

from agent import GeminiRouter, QwenRouter
from claude_router import ClaudeRouter
from model_loader import load_model


class ClaudeRouterTests(unittest.TestCase):
    def test_previous_completed_turns_precede_current_command(self):
        router = ClaudeRouter("test-key", "claude-test")
        response = {"content": [{"type": "text", "text": "Follow-up answer."}],
                    "stop_reason": "end_turn"}
        with patch("claude_router.urlopen") as open_url:
            open_url.return_value.__enter__.return_value = io.BytesIO(json.dumps(response).encode())
            router.route("tell me more", [], connected=None, frame=None,
                         recent_turns=(("last run", "It was busy."),))
            payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual([item["role"] for item in payload["messages"]],
                         ["user", "assistant", "user"])
        self.assertEqual(payload["messages"][1]["content"][0]["text"], "It was busy.")
        self.assertEqual(payload["messages"][2]["content"][0]["text"], "tell me more")

    def test_provider_selection(self):
        self.assertIsInstance(load_model({"LLM_PROVIDER": "claude", "ANTHROPIC_API_KEY": "key"}),
                              ClaudeRouter)
        self.assertIsInstance(load_model({"LLM_PROVIDER": "qwen"}), QwenRouter)
        self.assertIsInstance(load_model({"GEMINI_API_KEY": "key"}), GeminiRouter)
        self.assertEqual(load_model({"LLM_PROVIDER": "claude", "CLAUDE_API_KEY": "key",
                                     "CLAUDE_MODEL": "custom"}).model, "custom")
        with self.assertRaisesRegex(ValueError, "ANTHROPIC_API_KEY"):
            load_model({"LLM_PROVIDER": "claude"})

    def test_tool_call_and_camera_result(self):
        skill = type("Skill", (), {
            "identifier": "camera", "instructions": "Read the camera.",
            "tool_schemas": [{"type": "function", "name": "read_camera",
                              "description": "Read the camera", "parameters": {
                                  "type": "object", "properties": {}}}],
        })()
        router = ClaudeRouter("test-key", "claude-test")
        responses = [
            {"content": [{"type": "tool_use", "id": "toolu-1", "name": "read_camera",
                          "input": {}}], "stop_reason": "tool_use"},
            {"content": [{"type": "text", "text": "Camera is ready."}],
             "stop_reason": "end_turn"},
        ]
        with patch("claude_router.urlopen") as open_url:
            open_url.return_value.__enter__.side_effect = [
                io.BytesIO(json.dumps(response).encode()) for response in responses]
            first = router.route("show camera", [skill], connected=None, frame=b"jpeg",
                                 history=[])
            history = [*first["history"], {"type": "function_result",
                "call_id": "toolu-1", "name": "read_camera", "result": [
                    {"type": "text", "text": "Here is the camera"},
                    {"type": "image", "data": "YWJj", "mime_type": "image/jpeg"}]}]
            second = router.route("show camera", [skill], connected=None, frame=None,
                                  history=history)
            request = open_url.call_args.args[0]
            payload = json.loads(request.data)
        self.assertEqual(first["name"], "read_camera")
        self.assertEqual(second["answer"], "Camera is ready.")
        self.assertEqual(payload["messages"][0]["content"][1]["source"]["type"], "base64")
        self.assertEqual(payload["messages"][1]["content"][0]["type"], "tool_use")
        self.assertEqual(payload["messages"][2]["content"][0]["tool_use_id"], "toolu-1")
        self.assertEqual(payload["messages"][2]["content"][0]["content"][1]["type"], "image")
        self.assertEqual(payload["tools"][0]["input_schema"]["type"], "object")
        self.assertEqual(payload["output_config"]["effort"], "low")
        self.assertEqual(request.get_header("X-api-key"), "test-key")
        self.assertEqual(request.get_header("Anthropic-version"), "2023-06-01")


if __name__ == "__main__":
    unittest.main()
