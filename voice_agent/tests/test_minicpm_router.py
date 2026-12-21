"""MiniCPM's JSON bridge must fail closed before the shared workflow runs tools."""

import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import numpy as np

from agent import GeminiError, VoiceAgent
from minicpm_router import MiniCPMRouter, _decision, _messages, chat_url
from model_loader import load_model
from skills.tonypi.skill import TonyPiSkill
from workflow import ExecutionFlow
from threading import Event


class MiniCPMRouterTests(unittest.TestCase):
    def test_voice_gesture_identifies_then_dispatches_once(self):
        skill = TonyPiSkill("192.0.2.1", dry_run=True)
        router = MiniCPMRouter("http://localhost:8006")
        agent = VoiceAgent(router, [skill], feedback=False)
        agent.session_id = "test"
        agent.recent_turns.append(("hi", "Hello!"))
        skill.tools.dry_run = False
        ask = AsyncMock(side_effect=[
            '{"identify":true}',
            '{"tool":"identify_device","arguments":{"target":"tonypi","answer":"White humanoid"}}',
            '{"tool":"tonypi_call_tool","arguments":{"tool_name":"do_action","arguments":{"name":"wave","wait":true}}}',
            '{"answer":"TonyPi waved."}', '{"kind":"confirmed"}',
        ])
        with patch.object(router, "_ask", new=ask), patch("agent.record_event"), \
                patch.object(skill.tools, "_invoke", side_effect=[
                    '{"state":"running","phase":"balance"}',
                    '{"state":"running","phase":"balance"}',
                    '{"state":"done"}',
                    '{"state":"running","phase":"balance"}',
                ]) as invoke:
            reply = agent._dispatch("wave", "wave", Event(), from_glasses=True, frame=b"jpeg")
        self.assertEqual(reply, "TonyPi waved.")
        self.assertEqual([c.args[0] for c in invoke.call_args_list],
                         ["balance_status", "balance_status", "do_action", "balance_status"])
        self.assertEqual(invoke.call_args_list[2].args[1], {"name": "wave", "wait": True})
        self.assertNotIn("anBlZw==", str(ask.call_args_list[0]))
        self.assertIn("anBlZw==", str(ask.call_args_list[1]))
        self.assertNotIn("anBlZw==", str(ask.call_args_list[2]))

    def test_unclear_target_asks_without_dispatch(self):
        skill = TonyPiSkill("192.0.2.1", dry_run=True)
        router = MiniCPMRouter("http://localhost:8006")
        with patch.object(router, "_ask", new=AsyncMock(side_effect=[
            '{"identify":true}', '{"clarify":true}',
        ])):
            result = router.route("wave", [skill], connected="tonypi", frame=b"jpeg")
        self.assertIn("Which robot", result["answer"])

    def test_unverified_wave_never_completes_or_executes_a_fallback(self):
        skill = TonyPiSkill("192.0.2.1", dry_run=True)
        router = MiniCPMRouter("http://localhost:8006")
        events = []
        with patch.object(router, "_ask", new=AsyncMock(side_effect=[
            '{"identify":false}', '{"answer":"TonyPi is waving."}', '{"answer":"Done!"}',
        ])):
            reply = ExecutionFlow().run(
                cancel=Event(), frame=b"frame",
                decide=lambda view, history, timeout: router.route(
                    "wave", [skill], connected=None, frame=view, history=history),
                execute=lambda *_: self.fail("Unexpected robot call"),
                emit=lambda kind, data: events.append((kind, data)),
            )
        self.assertIn("couldn't verify", reply)
        self.assertEqual(events[-1][1]["outcome"], "unverified_action")

    def test_model_can_correct_an_unverified_answer(self):
        skill = TonyPiSkill("192.0.2.1", dry_run=True)
        router = MiniCPMRouter("http://localhost:8006")
        with patch.object(router, "_ask", new=AsyncMock(side_effect=[
            '{"answer":"TonyPi is waving."}', '{"tool":"tonypi_call_tool","arguments":{"tool_name":"do_action","arguments":{"name":"wave"}}}',
        ])):
            decision = router.route("TonyPi wave", [skill], connected=None, frame=None)
        self.assertEqual(decision["name"], "tonypi_call_tool")
        self.assertEqual(decision["arguments"]["arguments"], {"name": "wave"})

    def test_status_wrong_gesture_simulation_and_previous_turn_are_not_evidence(self):
        skill = TonyPiSkill("192.0.2.1", dry_run=True)
        claim = "TonyPi is waving."
        skill.execute("balance_status", {})
        skill.execute("do_action", {"name": "wave"})
        self.assertFalse(skill.supports_reply(claim))
        skill.tools.dry_run = False
        with patch.object(skill.tools, "call", return_value='{"state":"done"}'):
            skill.execute("do_action", {"name": "bow"})
            self.assertFalse(skill.supports_reply(claim))
            skill.execute("do_action", {"name": "wave"})
            self.assertTrue(skill.supports_reply(claim))
        skill.begin_workflow()
        self.assertFalse(skill.supports_reply(claim))

    def test_large_catalog_loads_only_the_model_selected_skill(self):
        router = MiniCPMRouter("http://localhost:8006")
        skills = [SimpleNamespace(
            identifier=name, description=name, context="available", instructions="i" * 13000,
            tool_schemas=[{"name": name + "_status", "parameters": {
                "type": "object", "properties": {}}}]) for name in ("first", "second")]
        ask = AsyncMock(side_effect=[
            '{"skill":"second"}', '{"tool":"second_status","arguments":{}}'])
        with patch.object(router, "_ask", new=ask):
            result = router.route("Check second", skills, connected=None, frame=None)
        self.assertEqual(result["name"], "second_status")
        selection_prompt = ask.call_args_list[0].args[0][0]["content"]
        action_prompt = ask.call_args_list[1].args[0][0]["content"]
        self.assertNotIn("i" * 13000, selection_prompt)
        self.assertIn("Skill: second", action_prompt)
        self.assertNotIn("Skill: first", action_prompt)
        self.assertEqual(len(result["history"]), 2)

    def test_large_catalog_rejects_unknown_selection_and_unloaded_tools(self):
        router = MiniCPMRouter("http://localhost:8006")
        skills = [SimpleNamespace(
            identifier=name, description=name, context="available", instructions="i" * 13000,
            tool_schemas=[{"name": name + "_status"}]) for name in ("first", "second")]
        for replies in (["{\"skill\":\"unknown\"}"] * 2,
                        ['{"skill":"first"}', '{"tool":"second_status"}',
                         '{"tool":"second_status"}']):
            with self.subTest(replies=replies), patch.object(
                    router, "_ask", new=AsyncMock(side_effect=replies)), \
                    self.assertRaises(GeminiError):
                router.route("Check status", skills, connected=None, frame=None)

    def test_large_catalog_selection_keeps_prior_tool_results(self):
        router = MiniCPMRouter("http://localhost:8006")
        skills = [SimpleNamespace(
            identifier=name, description=name, context="available", instructions="i" * 13000,
            tool_schemas=[]) for name in ("first", "second")]
        history = [{"type": "function_result", "name": "first_action",
                    "result": [{"type": "text", "text": "Action completed"}]}]
        ask = AsyncMock(side_effect=['{"skill":null}', '{"answer":"Done"}'])
        with patch.object(router, "_ask", new=ask):
            result = router.route("Finish", skills, connected=None, frame=None, history=history)
        self.assertEqual(result, {"answer": "Done"})
        for call in ask.call_args_list:
            self.assertIn("Action completed", str(call.args[0]))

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

    def test_audio_transcription_uses_pcm_chat_and_rejects_non_english_output(self):
        router = MiniCPMRouter("http://localhost:8006")
        audio = np.zeros(16000, dtype=np.float32)
        ask = AsyncMock(return_value="Give me a weather forecast for today.")
        with patch.object(router, "_ask", new=ask):
            segments, info = router.transcribe(audio)
        self.assertIsNone(info)
        self.assertEqual(segments[0].text, "Give me a weather forecast for today.")
        sent_audio = ask.call_args.args[0][1]["content"][1]
        self.assertEqual((sent_audio["type"], sent_audio["sample_rate"]), ("audio", 16000))
        with patch.object(router, "_ask", new=AsyncMock(return_value="给出天气预报")), \
                self.assertRaises(GeminiError):
            router.transcribe(audio)


if __name__ == "__main__":
    unittest.main()
