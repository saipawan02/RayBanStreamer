"""Wake gating, one Gemini decision, and retained TonyPi connection."""

import base64
import io
import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen

import agent as module
from skills.registry import load_skills
from skills.rospug.skill import RoSPugSkill
from skills.tonypi.skill import TonyPiSkill
from skills.tonypi.target_approach import ObservationError
from skills.tonypi.upper_body import TonyPiUpperBody
from text_input import serve_text_commands
from workflow import ToolFailure, ToolFramesResult, ToolImageResult


class FakeRouter:
    def __init__(self):
        self.target = "tonypi"
        self.calls = []

    def route(
        self, command, skills, *, connected, frame, history, timeout,
        recent_view=None, glasses_available=True, recent_turns=(),
    ):
        self.calls.append((command, connected, frame))
        if history:
            if command == "wave" and history[-1].get("name") == "identify_device":
                return {"name": "robot_action", "arguments": {"action": "wave"},
                        "id": "wave-1", "history": history}
            return None
        tools = {
            "connect TonyPi": ("connect_tonypi", {}),
            "disconnect TonyPi": ("disconnect_tonypi", {}),
            "robot status": ("tonypi_status", {}),
            "TonyPi status": ("tonypi_status", {}),
            "stand": ("robot_action", {"action": "stand"}),
            "TonyPi stand": ("robot_action", {"action": "stand"}),
        }
        if command in tools:
            name, arguments = tools[command]
            return {"name": name, "arguments": arguments, "id": name, "history": []}
        if frame is None and "tonypi" not in command.lower():
            return {"answer": "Which robot do you mean? Say its name or look at it while speaking."}
        if "wave" in command:
            if self.target == "none":
                return {"answer": "I'm not sure which robot you mean."}
            if "tonypi" not in command.lower():
                return {"name": "identify_device",
                        "arguments": {"target": self.target, "answer": "That is TonyPi."},
                        "id": "identify-1", "history": []}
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
        self.assertIn("Connected to TonyPi", self.agent.handle_command(
            "what is this", epoch=self.agent.command_epoch, frame=b"jpeg frame"))
        self.assertTrue(self.skill.connected)
        self.assertEqual(self.captures, [])
        with patch.object(module, "get_json", return_value={"sessions": ["session-two"]}):
            self.assertEqual(self.agent.handle_command(
                "wave", epoch=self.agent.command_epoch, frame=b"jpeg frame"),
                "TonyPi is waving.")
        self.assertTrue(self.skill.connected)
        self.assertEqual(self.captures, [])
        self.assertEqual(self.router.calls[-1], ("wave", "tonypi", b"jpeg frame"))

    def test_wave_connects_when_no_robot_is_connected(self):
        with patch.object(self.skill.tools, "connect_tonypi", wraps=self.skill.tools.connect_tonypi) as connect, \
             patch.object(self.skill.tools, "_send_action") as send:
            self.assertEqual(self.agent.handle_command(
                "wave", epoch=self.agent.command_epoch, frame=b"jpeg frame"),
                "TonyPi is waving.")
            self.assertEqual(self.agent.handle_command(
                "TonyPi stand", epoch=self.agent.command_epoch, frame=b"jpeg frame"),
                "TonyPi is standing still.")
        connect.assert_called_once_with()
        self.assertEqual([call.args[0] for call in send.call_args_list], ["wave", "stand"])
        self.assertEqual(self.router.calls[0], ("wave", None, b"jpeg frame"))

    def test_unclear_image_never_connects_or_moves(self):
        self.router.target = "none"
        with patch.object(self.skill.tools, "connect_tonypi") as connect, \
             patch.object(self.skill.tools, "_send_action") as send:
            self.assertIn("not sure which robot", self.agent.handle_command(
                "wave", epoch=self.agent.command_epoch, frame=b"unclear frame"))
            connect.assert_not_called()
            send.assert_not_called()

    def test_unnamed_robot_requires_frame_even_when_connected(self):
        self.agent.frame_capture = lambda session: (_ for _ in ()).throw(RuntimeError("no frame"))
        self.assertIn("Which robot", self.agent.handle_transcript("Hey Glasses, wave"))
        self.assertFalse(self.skill.connected)
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.assertIn("Which robot", self.agent.handle_transcript("Hey Glasses, wave"))

    def test_disconnect_forgets_robot_and_next_action_needs_camera(self):
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.assertEqual(
            self.agent.handle_transcript("Hey Glasses, disconnect TonyPi"),
            "Disconnected from TonyPi.",
        )
        self.agent.frame_capture = lambda session: (_ for _ in ()).throw(RuntimeError("no frame"))
        self.assertIn("Which robot", self.agent.handle_transcript("Hey Glasses, wave"))

    def test_invalid_action_is_rejected_before_connection(self):
        self.router.route = lambda *args, **kwargs: {
            "name": "robot_action", "arguments": {"action": "fly"}, "id": "bad-1",
        }
        with patch.object(self.skill.tools, "connect_tonypi") as connect:
            self.assertIn("action is unavailable", self.agent.handle_transcript(
                "Hey Glasses, TonyPi fly"))
            connect.assert_not_called()

    def test_named_robot_cannot_call_another_robots_tool(self):
        rospug = RoSPugSkill("http://192.0.2.10:8765", dry_run=True)
        agent = module.VoiceAgent(self.router, [self.skill, rospug], feedback=False)
        decision = {"name": "rospug_capabilities", "arguments": {}}
        with patch.object(rospug.tools, "read_skill", side_effect=AssertionError("Wrong robot")):
            result, frame = agent._apply_decision(
                decision, None, "What can TonyPi do?", threading.Event(),
                from_glasses=False,
            )
        self.assertIn("tonypi", result)
        self.assertIn("rospug", result)
        self.assertIsNone(frame)

    def test_unnamed_robot_action_requires_identification_from_this_frame(self):
        decision = {"name": "robot_action", "arguments": {"action": "wave"}}
        with patch.object(self.skill.tools, "_send_action") as send:
            result, frame = self.agent._apply_decision(
                decision, b"current frame", "wave", threading.Event(),
                from_glasses=False, identified_target={"name": None},
            )
        self.assertIn("identify", result.lower())
        self.assertIsNone(frame)
        send.assert_not_called()

    def test_feedback_does_not_block_next_command(self):
        live_agent = module.VoiceAgent(self.router, self.skill, feedback=True)
        release = threading.Event()
        with patch.object(live_agent, "_send_feedback", side_effect=lambda *_: release.wait(2)):
            start = time.monotonic()
            self.assertEqual(live_agent.handle_transcript("Hey Glasses, connect TonyPi"), "Connected to TonyPi.")
            self.assertEqual(live_agent.handle_transcript("Hey Glasses, TonyPi status"),
                             "TonyPi is connected.")
            self.assertLess(time.monotonic() - start, 0.5)
            release.set()
            live_agent.feedback_queue.join()

    def test_spoken_reply_keeps_details_within_word_limit(self):
        message = ("RoSPug is reachable and online at IP `192.168.1.5:8765`. "
                   "Here is its live status:\n- **Navigation:** active and localized.\n" * 20)
        spoken = module.spoken_reply(message)
        self.assertLess(len(spoken.split()), 50)
        self.assertIn("Navigation: active and localized", spoken)
        self.assertNotIn("192.168.1.5", spoken)
        self.assertEqual(module.spoken_reply("RoSPug is ready."), "RoSPug is ready.")
        self.assertEqual(module.spoken_reply("TonyPi is ready."), "Tony Pie is ready.")
        self.assertEqual(module.spoken_reply("RoSPug did not confirm nav_start: TimeoutError"),
                         "I couldn't confirm that action. Please try again.")
        report = ("Here's a summary of the last run:\n\nRun: five minutes\n\n"
                  "Lab Overview Busy\nThe lab was busy, with five people near the dock.\n"
                  "Equipment was active.")
        self.assertIn("The lab was busy, with five people near the dock.",
                      module.spoken_reply(report))

    def test_spoken_reply_reads_a_requested_place_list(self):
        answer = ("RoSPug can go to these named places:\n"
                  "dock front\nwood wall\nmakers lab sign\nmakers lab end\n"
                  "south east room\neast lounge\nnorth entrance\n"
                  "north east desks\nprinter corner\n"
                  "Tell me a place and RoSPug can go there.")
        spoken = module.spoken_reply(answer)
        self.assertLess(len(spoken.split()), 50)
        self.assertIn("dock front", spoken)
        self.assertIn("printer corner", spoken)
        self.assertIn("north east desks", spoken)

    def test_all_final_replies_stay_below_fifty_words(self):
        long_reply = " ".join(f"word{index}" for index in range(80))
        router = Mock()
        router.route.return_value = {"answer": long_reply}
        agent = module.VoiceAgent(router, self.skill, feedback=False)
        result = agent.handle_text("Give me a detailed report")
        self.assertEqual(len(result.split()), 49)
        self.assertEqual(agent.recent_turns[-1][1], result)

    def test_report_reply_removes_markdown_before_display_and_speech(self):
        report = ("**Run report:**\n- **Dock Front** — 4 people.\n"
                  "* **Wood Wall** — quiet.\n1. [Snapshot](http://example.com/image.jpg)")
        cleaned = module.clean_agent_text(report)
        self.assertEqual(cleaned, "Run report:\nDock Front 4 people.\n"
                         "Wood Wall quiet.\nSnapshot")
        self.assertNotIn("*", module.spoken_reply(report))
        self.assertNotIn("-", module.spoken_reply(report))
        self.assertEqual(module.clean_agent_text("Offset: -3.5 m; range 1-2 m."),
                         "Offset: minus 3.5 m; range 1 to 2 m.")
        self.assertEqual(module.clean_agent_text("makers_lab_sign: 1–2 people"),
                         "makers lab sign: 1 to 2 people")
        self.assertEqual(module.clean_agent_text("🔵 **Dock Front** · 5 people ⚠️ → docked"),
                         "Dock Front 5 people to docked")
        with patch.object(module.sys, "stdout", SimpleNamespace(encoding="cp1252")):
            self.assertEqual(module.console_safe("🔵"), "\\U0001f535")
        router = Mock()
        router.route.return_value = {"answer": report}
        agent = module.VoiceAgent(router, self.skill, feedback=False)
        with patch.object(module, "get_json", return_value={"sessions": []}):
            self.assertEqual(agent.handle_text("What happened?"), cleaned)

    def test_control_room_text_routes_without_wake_word_or_glasses_session(self):
        router = Mock()
        router.route.return_value = {"answer": "Ready."}
        running = module.VoiceAgent(router, self.skill, feedback=True)
        with patch.object(module, "get_json", return_value={"sessions": []}), \
             patch.object(module, "record_event") as records, serve_text_commands(running, port=0) as port:
            request = Request(
                f"http://127.0.0.1:{port}/command",
                data=b'{"text":"Are you ready?"}',
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request, timeout=5) as response:
                self.assertEqual(json.load(response), {"reply": "Ready."})
        self.assertEqual(router.route.call_args.args[0], "Are you ready?")
        self.assertTrue(running.feedback_queue.empty())
        records.assert_any_call("command", {"text": "are you ready", "source": "text"})

    def test_last_three_commands_and_final_replies_are_retained(self):
        router = Mock()
        router.route.side_effect = [
            {"answer": reply} for reply in ("First reply.", "Second reply.",
                                             "Third reply.", "Fourth reply.", "Fifth reply.")
        ]
        agent = module.VoiceAgent(router, self.skill, feedback=False)
        for command in ("first", "second", "third", "fourth", "follow up"):
            agent.handle_text(command)
        self.assertEqual(router.route.call_args.kwargs["recent_turns"], (
            ("second", "Second reply."), ("third", "Third reply."),
            ("fourth", "Fourth reply."),
        ))
        self.assertEqual(list(agent.recent_turns), [
            ("third", "Third reply."), ("fourth", "Fourth reply."),
            ("follow up", "Fifth reply."),
        ])
        self.assertEqual([step["type"] for step in module.previous_turn_steps(
            tuple(agent.recent_turns))],
            ["user_input", "model_output"] * 3)

    def test_recent_turns_clear_when_glasses_session_changes(self):
        self.agent.recent_turns.append(("previous", "Previous reply."))
        self.agent.session_id = "session-one"
        with patch.object(module, "get_json", return_value={"sessions": ["session-two"]}):
            self.agent._refresh_session()
        self.assertFalse(self.agent.recent_turns)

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
                target=lambda: responses.append(self.agent.handle_transcript(
                    "Hey Glasses, move TonyPi forward")),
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
            self.assertIn("did not confirm", self.agent.handle_transcript(
                "Hey Glasses, move TonyPi forward"))
        self.assertEqual([call.args[0] for call in send.call_args_list], ["forward", "stand"])
        self.router.route.assert_called_once()


class GeminiTests(unittest.TestCase):
    def test_follow_up_keeps_tonypi_view_without_offering_unavailable_glasses_camera(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        router = module.GeminiRouter("test-key", "test-model")
        glasses_capture = Mock(side_effect=AssertionError("No glasses view is available"))
        agent = module.VoiceAgent(router, [skill], feedback=False, frame_capture=glasses_capture)
        responses = [
            {"steps": [{"type": "function_call", "name": "capture_tonipy_stream",
                        "id": "camera-1", "arguments": {}}]},
            {"steps": [{"type": "model_output", "content": [
                {"type": "text", "text": "TonyPi sees a chair."},
            ]}]},
            {"steps": [{"type": "model_output", "content": [
                {"type": "text", "text": "I need a fresh view before moving toward the chair."},
            ]}]},
        ]
        with patch.object(module, "get_json", return_value={"sessions": []}), \
             patch.object(module, "record_event"), \
             patch("skills.tonypi.skill.snapshot_jpeg", return_value=b"tonypi-jpeg"), \
             patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.side_effect = [
                io.BytesIO(json.dumps(response).encode()) for response in responses
            ]
            self.assertEqual(agent.handle_text("what is in front of TonyPi?"),
                             "TonyPi sees a chair.")
            self.assertIn("fresh view", agent.handle_text("stand next to the chair"))
            follow_up = json.loads(open_url.call_args_list[2].args[0].data)
        self.assertIn("Most recent camera viewpoint: tonypi", follow_up["system_instruction"])
        self.assertNotIn("request_camera_view", {tool["name"] for tool in follow_up["tools"]})
        glasses_capture.assert_not_called()
        self.assertFalse(skill.connected)

    def test_tonypi_snapshot_reaches_model_as_tool_image(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        router = module.GeminiRouter("test-key", "test-model")
        glasses_capture = Mock(side_effect=AssertionError("Use TonyPi's camera"))
        agent = module.VoiceAgent(router, [skill], feedback=False, frame_capture=glasses_capture)
        responses = [
            {"steps": [{"type": "function_call", "name": "capture_tonipy_stream",
                        "id": "camera-1", "arguments": {}}]},
            {"steps": [{"type": "model_output", "content": [
                {"type": "text", "text": "TonyPi sees a table."},
            ]}]},
        ]
        with patch.object(module, "get_json", return_value={}), \
             patch.object(module, "record_event"), \
             patch("skills.tonypi.skill.snapshot_jpeg", return_value=b"tonypi-jpeg") as capture, \
             patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.side_effect = [
                io.BytesIO(json.dumps(response).encode()) for response in responses
            ]
            self.assertEqual(
                agent.handle_transcript("Hey Glasses, what does TonyPi see?"),
                "TonyPi sees a table.",
            )
            continued = json.loads(open_url.call_args_list[1].args[0].data)["input"]
        capture.assert_called_once_with("http://192.168.1.9:8081/stream")
        glasses_capture.assert_not_called()
        self.assertFalse(skill.connected)
        image = continued[-1]["result"][1]
        self.assertEqual(image["type"], "image")
        self.assertEqual(base64.b64decode(image["data"]), b"tonypi-jpeg")

    def test_tonypi_snapshot_failure_is_a_tool_failure(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        with patch("skills.tonypi.skill.snapshot_jpeg", side_effect=ObservationError("offline")):
            result = skill.execute("capture_tonipy_stream", {})
        self.assertIsInstance(result, module.ToolFailure)
        self.assertFalse(skill.connected)

    def test_tonypi_snapshot_recovers_stream_then_retries_once(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        with patch("skills.tonypi.skill.snapshot_jpeg", side_effect=[
            ObservationError("stalled"), b"fresh-jpeg",
        ]) as capture, patch.object(skill.tools, "recover_camera_stream", return_value=True) as recover:
            result = skill.execute("capture_tonipy_stream", {})
        self.assertIsInstance(result, ToolImageResult)
        self.assertEqual(result.jpeg, b"fresh-jpeg")
        recover.assert_called_once_with()
        self.assertEqual(capture.call_count, 2)

    def test_tonypi_scan_moves_head_and_captures_five_labeled_views(self):
        upper = TonyPiUpperBody(None, dry_run=True)
        skill = TonyPiSkill("192.168.1.9", dry_run=True, upper_body=upper)
        self.assertIn("tonypi_scan_surroundings", {
            tool["name"] for tool in skill.tool_schemas
        })
        self.assertIsInstance(skill.execute("tonypi_scan_surroundings", {}), ToolFailure)
        skill.tools.connected = True
        with patch("skills.tonypi.skill.SCAN_SETTLE_SECONDS", 0), \
             patch("skills.tonypi.skill.snapshot_jpeg", side_effect=[
                 f"frame-{index}".encode() for index in range(5)
             ]) as capture, patch.object(upper, "execute", wraps=upper.execute) as move:
            result = skill.execute("tonypi_scan_surroundings", {})
        self.assertIsInstance(result, ToolFramesResult)
        self.assertEqual([label for label, _ in result.frames], [
            "TonyPi left view", "TonyPi right view", "TonyPi up view",
            "TonyPi down view", "TonyPi center view",
        ])
        self.assertEqual(result.frames[-1][1], b"frame-4")
        self.assertEqual(capture.call_count, 5)
        self.assertEqual([call.args[1] for call in move.call_args_list], [
            {"pan": 1750, "tilt": 1500}, {"pan": 1250, "tilt": 1500},
            {"pan": 1500, "tilt": 1750}, {"pan": 1500, "tilt": 1250},
            {"pan": 1500, "tilt": 1500},
        ])

    def test_tonypi_scan_delivers_all_frames_to_model(self):
        upper = TonyPiUpperBody(None, dry_run=True)
        skill = TonyPiSkill("192.168.1.9", dry_run=True, upper_body=upper)
        skill.tools.connected = True
        agent = module.VoiceAgent(module.GeminiRouter("test-key", "test-model"),
                                  [skill], feedback=False)
        responses = [
            {"steps": [{"type": "function_call", "name": "tonypi_scan_surroundings",
                        "id": "scan-1", "arguments": {}}]},
            {"steps": [{"type": "model_output", "content": [{
                "type": "text", "text": "I see a chair to the left and a shelf to the right.",
            }]}]},
        ]
        with patch.object(module, "get_json", return_value={}), \
             patch.object(module, "record_event"), \
             patch("skills.tonypi.skill.SCAN_SETTLE_SECONDS", 0), \
             patch("skills.tonypi.skill.snapshot_jpeg", side_effect=[
                 f"frame-{index}".encode() for index in range(5)
             ]), patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.side_effect = [
                io.BytesIO(json.dumps(response).encode()) for response in responses
            ]
            reply = agent.handle_text("TonyPi, look around and tell me what you see")
            payload = json.loads(open_url.call_args_list[1].args[0].data)
        self.assertIn("chair to the left", reply)
        self.assertEqual(agent.recent_view, "tonypi")
        contents = payload["input"][-1]["result"]
        self.assertEqual([item["text"] for item in contents if item["type"] == "text" and
                          item["text"].startswith("TonyPi ")], [
            "TonyPi left view", "TonyPi right view", "TonyPi up view",
            "TonyPi down view", "TonyPi center view",
        ])
        images = [item for item in contents if item["type"] == "image"]
        self.assertEqual([base64.b64decode(item["data"]) for item in images], [
            f"frame-{index}".encode() for index in range(5)
        ])

    def test_tonypi_scan_stops_before_next_head_move_when_cancelled(self):
        upper = TonyPiUpperBody(None, dry_run=True)
        skill = TonyPiSkill("192.168.1.9", dry_run=True, upper_body=upper)
        skill.tools.connected = True
        cancel = threading.Event()

        def capture(url):
            cancel.set()
            return b"first-frame"

        with patch("skills.tonypi.skill.SCAN_SETTLE_SECONDS", 0), \
             patch("skills.tonypi.skill.snapshot_jpeg", side_effect=capture) as camera, \
             patch.object(upper, "execute", wraps=upper.execute) as move:
            result = skill.execute_step("tonypi_scan_surroundings", {}, cancel)
        self.assertIsInstance(result, ToolFailure)
        self.assertEqual(move.call_count, 1)
        camera.assert_called_once()

    def test_visual_step_requires_a_frame_then_returns_new_image_without_calibration(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        skill.tools.connected = True
        skill.begin_workflow()
        arguments = {"target": "chair", "action": "forward_step"}
        self.assertIsInstance(skill.execute("tonypi_visual_step", arguments), ToolFailure)
        with patch("skills.tonypi.skill.snapshot_jpeg", side_effect=[b"before", b"after"]), \
             patch.object(skill.tools, "robot_action", return_value="Step accepted.") as action:
            self.assertIsInstance(skill.execute("capture_tonipy_stream", {}), ToolImageResult)
            result = skill.execute("tonypi_visual_step", arguments)
        self.assertIsInstance(result, ToolImageResult)
        self.assertEqual(result.jpeg, b"after")
        action.assert_called_once()
        self.assertEqual(action.call_args.args[0], "forward_step")
        self.assertEqual(skill.visual_steps, 1)

    def test_visual_steps_can_continue_past_previous_count_limit(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        skill.tools.connected = True
        skill.begin_workflow()
        with patch("skills.tonypi.skill.snapshot_jpeg", return_value=b"frame"), \
             patch.object(skill.tools, "robot_action", return_value="Step accepted.") as action:
            skill.execute("capture_tonipy_stream", {})
            for _ in range(7):
                self.assertIsInstance(skill.execute(
                    "tonypi_visual_step", {"target": "chair", "action": "forward_step"},
                ), ToolImageResult)
        self.assertEqual(action.call_count, 7)

    def test_visual_approach_requires_large_lower_frame_target_before_success(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        skill.tools.connected = True
        skill.begin_workflow()
        with patch("skills.tonypi.skill.snapshot_jpeg", return_value=b"frame"), \
             patch.object(skill.tools, "robot_action", return_value="Step accepted."):
            skill.execute("capture_tonipy_stream", {})
            skill.execute("tonypi_visual_step", {
                "target": "chair", "action": "forward_step",
            })
        self.assertTrue(skill.needs_visual_completion)
        result = skill.execute("tonypi_finish_approach", {
            "status": "very_close", "target_box": {
                "left": 300, "top": 300, "right": 600, "bottom": 850,
            },
        })
        self.assertIn("does not yet fill", result)
        self.assertTrue(skill.needs_visual_completion)
        result = skill.execute("tonypi_finish_approach", {
            "status": "very_close", "target_box": {
                "left": 100, "top": 100, "right": 900, "bottom": 950,
            },
        })
        self.assertIn("visual closeness", result)
        self.assertFalse(skill.needs_visual_completion)

    def test_visual_approach_uncertainty_stops_without_arrival_claim(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        skill.visual_steps = 1
        result = skill.execute("tonypi_finish_approach", {"status": "uncertain"})
        self.assertIsInstance(result, ToolFailure)
        self.assertIn("uncertain", result)
        self.assertFalse(skill.needs_visual_completion)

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

    def test_gemini_receives_only_previous_commands_and_final_replies(self):
        response = io.BytesIO(b'{"steps":[{"type":"model_output","content":[{"type":"text","text":"More details."}]}]}')
        with patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            module.GeminiRouter("test-key", "test-model").route(
                "tell me more", [], connected=None, frame=None,
                recent_turns=(("last run", "It was busy."),),
            )
            payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual([step["type"] for step in payload["input"]],
                         ["user_input", "model_output", "user_input"])
        self.assertEqual(payload["input"][1]["content"][0]["text"], "It was busy.")
        self.assertEqual(payload["input"][2]["content"][0]["text"], "tell me more")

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

    def test_default_flow_has_no_fixed_action_count(self):
        from workflow import ExecutionFlow

        def decide(frame, history, timeout):
            if len(history) == 15:
                return {"answer": "Finished after fresh observations."}
            return {"name": "step", "id": f"step-{len(history)}", "arguments": {}}

        execute = Mock(return_value=("Step accepted.", None))
        result = ExecutionFlow().run(
            cancel=threading.Event(), frame=None, decide=decide, execute=execute, emit=Mock(),
        )
        self.assertEqual(result, "Finished after fresh observations.")
        self.assertEqual(execute.call_count, 15)

    def test_flow_rechecks_premature_visual_arrival_claim(self):
        from workflow import ExecutionFlow

        awaiting_finish = False
        decisions = Mock(side_effect=[
            {"name": "tonypi_visual_step", "id": "step-1", "arguments": {}},
            {"answer": "I arrived."},
            {"name": "tonypi_finish_approach", "id": "finish-1", "arguments": {}},
            {"answer": "The object now fills the lower camera view."},
        ])

        def execute(call, frame):
            nonlocal awaiting_finish
            awaiting_finish = call["name"] == "tonypi_visual_step"
            return "Movement accepted." if awaiting_finish else "Visual closeness confirmed.", None

        result = ExecutionFlow().run(
            cancel=threading.Event(), frame=None, decide=decisions, execute=execute,
            emit=Mock(), completion_required=lambda: awaiting_finish,
        )
        self.assertEqual(result, "The object now fills the lower camera view.")
        self.assertEqual(decisions.call_count, 4)
        reminder = decisions.call_args_list[2].args[1][-1]
        self.assertIn("Visual approach is still unverified", reminder["content"][0]["text"])

    def test_flow_reports_unverified_arrival_if_model_keeps_stopping(self):
        from workflow import ExecutionFlow

        steps = 0

        def decide(frame, history, timeout):
            if not history:
                return {"name": "tonypi_visual_step", "id": "step-1", "arguments": {}}
            return {"answer": "I arrived."}

        def execute(call, frame):
            nonlocal steps
            steps += 1
            return "Movement accepted.", None

        result = ExecutionFlow().run(
            cancel=threading.Event(), frame=None, decide=decide, execute=execute,
            emit=Mock(), completion_required=lambda: steps > 0,
        )
        self.assertEqual(result, "The visual approach stopped without confirmed proximity.")
        self.assertEqual(steps, 1)

    def test_new_camera_image_discards_preplanned_movement_calls(self):
        from workflow import ExecutionFlow

        decisions = Mock(side_effect=[
            {"calls": [
                {"name": "capture_tonipy_stream", "id": "camera-1", "arguments": {}},
                {"name": "tonypi_visual_step", "id": "move-1", "arguments": {
                    "target": "chair", "action": "forward_step",
                }},
            ]},
            {"answer": "I checked the new image before moving."},
        ])
        execute = Mock(return_value=("Fresh frame.", b"jpeg"))
        result = ExecutionFlow().run(
            cancel=threading.Event(), frame=None, decide=decisions,
            execute=execute, emit=Mock(),
        )
        self.assertIn("checked the new image", result)
        execute.assert_called_once()
        self.assertEqual(execute.call_args.args[0]["name"], "capture_tonipy_stream")
        self.assertEqual(decisions.call_count, 2)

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

    def test_tool_failure_stops_remaining_gemini_calls(self):
        from workflow import ExecutionFlow, ToolFailure

        decide = Mock(return_value={"calls": [
            {"name": "move_arms", "id": "arms"},
            {"name": "move_head", "id": "head"},
        ]})
        execute = Mock(return_value=(ToolFailure("Arm request failed."), None))
        result = ExecutionFlow().run(
            cancel=threading.Event(), frame=None, decide=decide, execute=execute, emit=Mock(),
        )
        self.assertEqual(result, "Arm request failed.")
        execute.assert_called_once()
        self.assertEqual(execute.call_args.args[0]["id"], "arms")
        decide.assert_called_once()


if __name__ == "__main__":
    unittest.main()
