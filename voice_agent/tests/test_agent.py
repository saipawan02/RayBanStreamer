"""Wake gating, one Gemini decision, and retained TonyPi connection."""

import io
import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import agent as module
from skills.registry import load_skills
from skills.tonypi.skill import TonyPiSkill


class FakeRouter:
    def __init__(self):
        self.target = "tonypi"
        self.calls = []

    def route(self, command, skills, *, connected, frame, history, timeout):
        self.calls.append((command, connected, frame))
        if history:
            return None
        if "wave" in command:
            if self.target == "none":
                return {"answer": "I'm not sure which robot you mean."}
            return {"name": "robot_action", "arguments": {"action": "wave"},
                    "id": "wave-1", "history": []}
        return {
            "name": "identify_device",
            "arguments": {"target": self.target, "answer": "That is TonyPi."},
            "id": "identify-1", "history": [],
        }


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.sessions = patch.object(module, "get_json", return_value={"sessions": ["session-one"]})
        self.sessions.start()
        self.skill = TonyPiSkill("192.168.1.9", dry_run=True)
        self.router = FakeRouter()
        self.captures = []
        self.agent = module.VoiceAgent(
            self.router, self.skill, feedback=False,
            frame_capture=lambda session: self.captures.append(session) or b"jpeg frame",
        )

    def tearDown(self):
        self.skill.reset()
        self.sessions.stop()

    def test_question_identifies_connects_and_retains_connection(self):
        self.assertIsNone(self.agent.handle_transcript("what is this"))
        self.assertIn("Connected to TonyPi", self.agent.handle_transcript("Hey Glasses, what is this"))
        self.assertTrue(self.skill.connected)
        self.assertEqual(self.captures, ["session-one"])
        with patch.object(module, "get_json", return_value={"sessions": ["session-two"]}):
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, wave"), "TonyPi is waving.")
        self.assertTrue(self.skill.connected)
        self.assertEqual(self.captures, ["session-one"])
        self.assertEqual(self.router.calls[-1], ("wave", "tonypi", None))

    def test_wave_connects_when_no_robot_is_connected(self):
        with patch.object(self.skill.tools, "connect_tonypi", wraps=self.skill.tools.connect_tonypi) as connect, \
             patch.object(self.skill.tools, "_send_action") as send:
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, wave"), "TonyPi is waving.")
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, stand"), "TonyPi is standing still.")
        connect.assert_called_once_with()
        self.assertEqual([call.args[0] for call in send.call_args_list], ["wave", "stand"])
        self.assertEqual(self.router.calls[0], ("wave", None, b"jpeg frame"))

    def test_unclear_image_never_connects_or_moves(self):
        self.router.target = "none"
        with patch.object(self.skill.tools, "connect_tonypi") as connect, \
             patch.object(self.skill.tools, "_send_action") as send:
            self.assertIn("not sure which robot", self.agent.handle_transcript("Hey Glasses, wave"))
            connect.assert_not_called()
            send.assert_not_called()

    def test_camera_required_only_until_connected(self):
        self.agent.frame_capture = lambda session: (_ for _ in ()).throw(RuntimeError("no frame"))
        self.assertIn("live camera", self.agent.handle_transcript("Hey Glasses, wave"))
        self.assertFalse(self.skill.connected)
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.assertEqual(self.agent.handle_transcript("Hey Glasses, wave"), "TonyPi is waving.")

    def test_disconnect_forgets_robot_and_next_action_needs_camera(self):
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.assertEqual(
            self.agent.handle_transcript("Hey Glasses, disconnect TonyPi"),
            "Disconnected from TonyPi.",
        )
        self.agent.frame_capture = lambda session: (_ for _ in ()).throw(RuntimeError("no frame"))
        self.assertIn("live camera", self.agent.handle_transcript("Hey Glasses, wave"))

    def test_invalid_action_is_rejected_before_connection(self):
        self.router.route = lambda *args, **kwargs: {
            "name": "robot_action", "arguments": {"action": "fly"}, "id": "bad-1",
        }
        with patch.object(self.skill.tools, "connect_tonypi") as connect:
            self.assertIn("action is unavailable", self.agent.handle_transcript("Hey Glasses, fly"))
            connect.assert_not_called()

    def test_feedback_does_not_block_next_command(self):
        live_agent = module.VoiceAgent(self.router, self.skill, feedback=True)
        release = threading.Event()
        with patch.object(live_agent, "_send_feedback", side_effect=lambda *_: release.wait(2)):
            start = time.monotonic()
            self.assertEqual(live_agent.handle_transcript("Hey Glasses, connect TonyPi"), "Connected to TonyPi.")
            self.assertEqual(live_agent.handle_transcript("Hey Glasses, robot status"), "TonyPi is connected.")
            self.assertLess(time.monotonic() - start, 0.5)
            release.set()
            live_agent.feedback_queue.join()

    def test_stop_interrupts_motion_and_discards_commands_queued_before_it(self):
        moving = threading.Event()
        responses = []
        self.skill.tools.pulse_seconds = 5
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.router.route = Mock(return_value={
            "name": "robot_action", "arguments": {"action": "forward"},
            "id": "move-1", "history": [],
        })
        epoch = self.agent.command_epoch

        def send(action):
            if action == "forward":
                moving.set()

        with patch.object(self.skill.tools, "_send_action", side_effect=send) as sent:
            worker = threading.Thread(
                target=lambda: responses.append(self.agent.handle_transcript("Hey Glasses, move forward")),
                daemon=True,
            )
            worker.start()
            self.assertTrue(moving.wait(2))
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, stop"), "TonyPi is standing still.")
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(responses, ["Workflow stopped."])
            self.assertIsNone(self.agent.handle_command("move backward", epoch=epoch))
        actions = [call.args[0] for call in sent.call_args_list]
        self.assertEqual(actions[0], "forward")
        self.assertTrue(all(action == "stand" for action in actions[1:]))
        self.router.route.assert_called_once()

    def test_workflow_halts_on_ambiguous_motion_failure(self):
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.router.route = Mock(return_value={
            "name": "robot_action", "arguments": {"action": "forward"},
            "id": "move-1", "history": [],
        })
        with patch.object(self.skill.tools, "_send_action", side_effect=[TimeoutError(), None]) as send:
            self.assertIn("did not confirm", self.agent.handle_transcript("Hey Glasses, move forward"))
        self.assertEqual([call.args[0] for call in send.call_args_list], ["forward", "stand"])
        self.router.route.assert_called_once()


class GeminiTests(unittest.TestCase):
    def test_request_contains_command_image_actual_tools_and_high_thinking(self):
        response = io.BytesIO(json.dumps({"steps": [{
            "type": "function_call", "name": "robot_action", "id": "wave-1",
            "arguments": {"action": "wave"},
        }]}).encode())
        with patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            result = module.GeminiRouter("test-key", "test-model").route(
                "wave", [TonyPiSkill("192.168.1.9", dry_run=True)],
                connected=None, frame=b"jpeg frame",
            )
            payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual(result["arguments"]["action"], "wave")
        self.assertEqual(len(payload["input"][0]["content"]), 2)
        self.assertEqual(payload["input"][0]["content"][1]["type"], "image")
        self.assertIn("robot_action", {tool["name"] for tool in payload["tools"]})
        self.assertEqual(payload["generation_config"]["thinking_level"], "high")

    def test_new_skill_uses_model_selected_tool_without_a_camera(self):
        tool = {
            "type": "function", "name": "read_timer", "description": "Read the timer",
            "parameters": {"type": "object", "properties": {}},
        }
        timer = SimpleNamespace(
            identifier="timer", instructions="Read the timer.", tool_schemas=[tool],
            execute=Mock(return_value="Five minutes."),
        )
        router = module.GeminiRouter("test-key", "test-model")
        frame_capture = Mock(side_effect=AssertionError("Timer must not need a camera"))
        agent = module.VoiceAgent(router, [timer], feedback=False, frame_capture=frame_capture)
        responses = [
            io.BytesIO(json.dumps({"steps": [{
                "type": "function_call", "name": "read_timer", "id": "timer-1", "arguments": {},
            }]}).encode()),
            io.BytesIO(b'{"steps": []}'),
        ]
        with patch.object(module, "get_json", return_value={"sessions": []}), \
             patch.object(module, "record_event"), patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.side_effect = responses
            self.assertEqual(agent.handle_transcript("Hey Glasses, how long is left?"), "Five minutes.")
            self.assertEqual(json.loads(open_url.call_args.args[0].data)["tools"], [tool])
        timer.execute.assert_called_once_with("read_timer", {})
        frame_capture.assert_not_called()

    def test_model_chains_tools_across_skills_using_actual_results(self):
        tools = [{
            "type": "function", "name": name, "description": name,
            "parameters": {"type": "object", "properties": {}},
        } for name in ("read_timer", "read_temperature")]
        skills = [
            SimpleNamespace(identifier=tool["name"], instructions=tool["description"],
                            tool_schemas=[tool], execute=Mock(return_value=result))
            for tool, result in zip(tools, ("Five minutes", "21 C"))
        ]
        history = [
            {"type": "thought", "signature": "opaque"},
            {"type": "function_call", "name": "read_timer", "id": "timer-1", "arguments": {}},
        ]
        responses = [
            {"steps": history},
            {"steps": [{"type": "function_call", "name": "read_temperature",
                        "id": "temp-1", "arguments": {}}]},
            {"steps": [{"type": "model_output", "content": [
                {"type": "text", "text": "Five minutes left and 21 C."},
            ]}]},
        ]
        router = module.GeminiRouter("test-key", "test-model")
        agent = module.VoiceAgent(router, skills, feedback=False)
        with patch.object(module, "get_json", return_value={}), patch.object(module, "record_event"), \
             patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.side_effect = [
                io.BytesIO(json.dumps(response).encode()) for response in responses
            ]
            self.assertEqual(agent.handle_transcript("Hey Glasses, time and temperature"),
                             "Five minutes left and 21 C.")
            continued = json.loads(open_url.call_args_list[1].args[0].data)["input"]
            self.assertEqual(continued[1:3], history)
            self.assertEqual(continued[3]["call_id"], "timer-1")
            self.assertEqual(continued[3]["result"][0]["text"], "Five minutes")
        for skill in skills:
            skill.execute.assert_called_once_with(skill.identifier, {})

    def test_loader_applies_configuration_and_skill_selection(self):
        [robot] = load_skills({
            "VOICE_AGENT_SKILLS": "tonypi", "TONYPI_HOST": "192.0.2.10",
        }, dry_run=True)
        self.assertEqual(robot.identifier, "tonypi")
        self.assertEqual(robot.tools.host, "192.0.2.10")
        self.assertTrue(robot.tools.dry_run)

    def test_flow_stops_at_tool_limit(self):
        from workflow import ExecutionFlow

        def decide(frame, history, timeout):
            return {"name": "observe", "id": str(len(history)), "history": history}

        run_step = Mock(return_value=("Observation received.", None))
        result = ExecutionFlow(max_steps=2).run(
            cancel=threading.Event(), frame=None, decide=decide, execute=run_step, emit=Mock(),
        )
        self.assertIn("action limit", result)
        self.assertEqual(run_step.call_count, 2)

    def test_model_retry_does_not_repeat_previous_tool(self):
        from workflow import ExecutionFlow, TransientModelError

        decide = Mock(side_effect=[
            {"name": "move", "id": "move-1", "history": []},
            TransientModelError("temporary outage"),
            {"answer": "Movement command accepted."},
        ])
        run_step = Mock(return_value=("Movement command accepted.", None))
        result = ExecutionFlow().run(
            cancel=threading.Event(), frame=None, decide=decide, execute=run_step, emit=Mock(),
        )
        self.assertEqual(result, "Movement command accepted.")
        run_step.assert_called_once()
        self.assertEqual(decide.call_args_list[1].args[1], decide.call_args_list[2].args[1])


if __name__ == "__main__":
    unittest.main()
