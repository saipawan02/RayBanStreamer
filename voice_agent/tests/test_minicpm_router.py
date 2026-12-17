"""MiniCPM's JSON bridge must fail closed before the shared workflow runs tools."""

import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from agent import GeminiError
from minicpm_router import MiniCPMRouter, _decision, _messages, chat_url
from model_loader import load_model


class MiniCPMRouterTests(unittest.TestCase):
    def test_selects_provider_without_changing_existing_providers(self):
        router = load_model({"LLM_PROVIDER": "minicpm", "MINICPM_URL": "https://example.test:8006"})
        self.assertIsInstance(router, MiniCPMRouter)
        self.assertEqual(router.url, "wss://example.test:8006/v1/realtime?mode=chat")
        self.assertEqual(chat_url("ws://localhost:8006/v1/realtime"),
                         "ws://localhost:8006/v1/realtime?mode=chat")

    def test_rejects_unavailable_or_malformed_tool_calls(self):
        for raw in ('{"tool":"robot_move","arguments":{}}',
                    '{"tool":"inspect","arguments":[]}',
                    '{"tool":[],"arguments":{}}', '{"tool":"inspect"'):
            with self.subTest(raw=raw), self.assertRaises(GeminiError):
                _decision(raw, {"inspect"})
        self.assertEqual(_decision('{"tool":"inspect","arguments":{}}', {"inspect"})["name"],
                         "inspect")

    def test_continuation_includes_tool_result_and_camera_image(self):
        messages = _messages([
            {"type": "user_input", "content": [{"type": "text", "text": "What is this?"}]},
            {"type": "function_call", "name": "inspect", "arguments": {}, "id": "one"},
            {"type": "function_result", "name": "inspect", "result": [
                {"type": "text", "text": "Fresh frame"},
                {"type": "image", "data": "aGVsbG8=", "mime_type": "image/jpeg"}],
             "call_id": "one"},
        ], "English only")
        self.assertEqual(messages[-1]["role"], "user")
        self.assertEqual(messages[-1]["content"][-1]["type"], "image")

    def test_accepts_tool_call_wrapper_without_arguments(self):
        decision = _decision('<tool_call>\n{"tool":"inspect"}\n</tool_call', {"inspect"})
        self.assertEqual((decision["name"], decision["arguments"]), ("inspect", {}))
        self.assertEqual(_decision('Sure: {"answer":"ok"}', {"inspect"}), {"answer": "ok"})
        with self.assertRaises(GeminiError):
            _decision('<tool_call>{"tool":"robot_move"}</tool_call>', {"inspect"})

    def test_native_tool_call_format_after_leaked_reasoning(self):
        raw = ('I need a fresh frame {not json}.\n</think>\n\n<tool_call>\n'
               '{"name": "inspect", "arguments": {}}\n</tool_call')
        decision = _decision(raw, {"inspect"})
        self.assertEqual((decision["name"], decision["arguments"]), ("inspect", {}))

    def test_plain_prose_is_an_answer_but_broken_tool_calls_are_not(self):
        self.assertEqual(_decision("I see a desk.", {"inspect"}), {"answer": "I see a desk."})
        for raw in ('<tool_call>{"tool": "inspect"', '{"tool": "inspect"', "tool_call inspect", ""):
            with self.subTest(raw=raw), self.assertRaises(GeminiError):
                _decision(raw, {"inspect"})

    def test_prose_without_an_image_is_retried_then_rejected(self):
        router = MiniCPMRouter("http://localhost:8006")
        ask = AsyncMock(side_effect=["You are looking at a room.", '{"tool":"inspect"}'])
        skill = SimpleNamespace(identifier="inspection", description="d", context="c",
                                instructions="i", tool_schemas=[{"name": "inspect", "description": "I",
                                "parameters": {"type": "object", "properties": {}}}])
        with patch.object(router, "_ask", new=ask):
            decision = router.route("What is this?", [skill], connected=None, frame=None,
                                    glasses_available=False)
        self.assertEqual(decision["name"], "inspect")
        self.assertEqual(ask.await_count, 2)
        with patch.object(router, "_ask", new=AsyncMock(return_value="A room.")), \
                self.assertRaises(GeminiError):
            router.route("What is this?", [skill], connected=None, frame=None, glasses_available=False)
        with patch.object(router, "_ask", new=AsyncMock(return_value="A desk.")):
            decision = router.route("What is this?", [skill], connected=None, frame=b"jpeg",
                                    glasses_available=False)
        self.assertEqual(decision, {"answer": "A desk."})

    def test_invented_answer_to_a_visual_question_becomes_a_camera_request(self):
        router = MiniCPMRouter("http://localhost:8006")
        skill = SimpleNamespace(identifier="tonypi_like", description="d", context="c",
                                instructions="i", tool_schemas=[], stream_resources=[],
                                visually_identifiable=True)
        invented = AsyncMock(return_value='{"answer":"I see a desk."}')
        for question in ("what can i see in front of me", "What am I looking at?", "what is this"):
            with self.subTest(question=question), patch.object(router, "_ask", new=invented):
                decision = router.route(question, [skill], connected=None, frame=None,
                                        glasses_available=True)
                self.assertEqual(decision["name"], "request_camera_view")
        with patch.object(router, "_ask", new=invented):  # not visual, or an image is present
            self.assertEqual(router.route("what time is it", [skill], connected=None, frame=None,
                                          glasses_available=True), {"answer": "I see a desk."})
            self.assertEqual(router.route("what is this", [skill], connected=None, frame=b"jpeg",
                                          glasses_available=True), {"answer": "I see a desk."})

    def test_replayed_assistant_turns_keep_json_contract(self):
        messages = _messages([
            {"type": "user_input", "content": [{"type": "text", "text": "hi"}]},
            {"type": "model_output", "content": [{"type": "text", "text": "hi there"}]},
        ], "English only")
        self.assertEqual(messages[-1]["content"], '{"answer": "hi there"}')

    def test_warm_up_sends_the_full_system_prompt_and_ignores_gateway_errors(self):
        router = MiniCPMRouter("http://localhost:8006")
        skill = SimpleNamespace(identifier="inspection", description="Read-only inspection",
                                context="available", instructions="Inspect when asked.",
                                tool_schemas=[{"name": "inspect", "description": "Inspect",
                                               "parameters": {"type": "object", "properties": {}}}])
        ask = AsyncMock(return_value='{"answer":"hi"}')
        with patch.object(router, "_ask", new=ask):
            router.warm_up([skill])
        system = ask.call_args.args[0][0]
        self.assertEqual(system["role"], "system")
        self.assertIn("Inspect when asked.", system["content"])
        self.assertIn('"inspect"', system["content"])
        with patch.object(router, "_ask", new=AsyncMock(side_effect=GeminiError("down"))):
            router.warm_up([skill])

    def test_route_returns_one_workflow_tool_call(self):
        router = MiniCPMRouter("http://localhost:8006")
        skill = SimpleNamespace(identifier="inspection", description="Read-only inspection",
                                context="available", instructions="Inspect when asked.",
                                tool_schemas=[{"name": "inspect", "description": "Inspect",
                                               "parameters": {"type": "object", "properties": {}}}])
        with patch.object(router, "_ask", new=AsyncMock(
                return_value='{"tool":"inspect","arguments":{}}')):
            decision = router.route("Inspect", [skill], connected=None, frame=None)
        self.assertEqual(decision["name"], "inspect")
        self.assertEqual(decision["history"][-1]["name"], "inspect")


if __name__ == "__main__":
    unittest.main()
