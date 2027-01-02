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
from text_input import serve_text_commands
from workflow import ToolFailure, ToolFramesResult, ToolImageResult


class SpeechInputTests(unittest.TestCase):
    def test_phone_transcript_input_does_not_start_a_second_recognizer(self):
        agent = SimpleNamespace()
        with patch.object(module, "load_local_env", return_value={"VOICE_INPUT": "meta_dat"}), \
                patch.object(module.threading, "Event") as event, \
                patch("speech.WakeWhisper") as recognizer:
            module.listen_rtsp(agent)
        self.assertEqual(agent.speech_backend, "meta_dat")
        event.return_value.wait.assert_called_once_with()
        recognizer.assert_not_called()

    def test_unknown_voice_input_fails_before_starting_capture(self):
        with patch.object(module, "load_local_env", return_value={"VOICE_INPUT": "typo"}), \
                self.assertRaisesRegex(ValueError, "VOICE_INPUT"):
            module.listen_rtsp(SimpleNamespace())


class FakeRouter:
    def __init__(self):
        self.target = "tonypi"
        self.calls = []
        self.identified = []

    def identify(self, frame, skills, timeout=30):
        self.identified.append(frame)
        return None if self.target == "none" else self.target

    def route(
        self, command, skills, *, connected, frame, history, timeout,
        recent_view=None, glasses_available=True, recent_turns=(), current_robot=None,
    ):
        self.calls.append((command, connected, frame))
        if history:
            if command == "wave" and history[-1].get("name") == "identify_device":
                return {"name": "tonypi_call_tool", "arguments": {"tool_name": "do_action", "arguments": {"name": "wave"}},
                        "id": "wave-1", "history": history}
            return None
        tools = {
            "connect TonyPi": ("tonypi_call_tool", {"tool_name": "balance_status", "arguments": {}}),
            "robot status": ("tonypi_call_tool", {"tool_name": "balance_status", "arguments": {}}),
            "TonyPi status": ("tonypi_call_tool", {"tool_name": "balance_status", "arguments": {}}),
        }
        if command in tools:
            name, arguments = tools[command]
            return {"name": name, "arguments": arguments, "id": name, "history": []}
        if frame is None and "tonypi" not in command.lower():
            return {"answer": "Which robot do you mean? Say its name or look at it while speaking."}
        if "wave" in command:
            if "tonypi" not in command.lower():
                return {"name": "identify_device",
                        "arguments": {},
                        "id": "identify-1", "history": []}
            return {"name": "tonypi_call_tool", "arguments": {"tool_name": "do_action", "arguments": {"name": "wave"}},
                    "id": "wave-1", "history": []}
        return {
            "name": "identify_device",
            "arguments": {},
            "id": "identify-1", "history": [],
        }


class AgentTests(unittest.TestCase):
    def test_model_confirmed_robot_name_reaches_its_tool_without_identification(self):
        decisions = [
            {"name": "tonypi_call_tool", "arguments": {
                "tool_name": "balance_status", "arguments": {},
            }, "id": "status-1", "selected_robot": "tonypi"},
            {"answer": "TonyPi is ready."},
        ]
        with patch.object(self.router, "route", side_effect=decisions), \
                patch.object(self.agent, "_apply_decision", return_value=("ready", None)) as apply:
            reply = self.agent.handle_command(
                "Check Tony P's status", epoch=self.agent.command_epoch, source="text")
        self.assertEqual(reply, "TonyPi is ready.")
        self.assertEqual(apply.call_args.kwargs["identified_target"]["name"], "tonypi")

    def test_wake_only_speaks_greeting(self):
        with patch.object(self.agent, "_speak") as speak:
            self.agent.start_conversation()
        speak.assert_called_once_with("Hi, what would you like to do?")
        self.assertGreater(self.agent.conversation_until, time.monotonic())

    def test_greeting_playback_starts_idle_window_even_after_delay(self):
        self.agent.session_id = "session-one"
        self.agent.conversation_until = time.monotonic() - 1
        with patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value = io.BytesIO(b'{"status":"played"}')
            self.agent._send_feedback("session-one", "Hi, what would you like to do?")
        self.assertGreater(self.agent.conversation_until, time.monotonic())

    def test_model_judges_the_closing_with_the_last_reply(self):
        self.agent._speak("Anything else?")
        with patch.object(self.router, "ends_conversation", create=True, return_value=True) as check:
            self.assertTrue(self.agent.wants_to_end("Nope"))
        self.assertEqual(check.call_args.args[:2], ("Nope", "Anything else?"))

    def test_conversation_stays_open_when_the_closing_check_fails(self):
        with patch.object(self.router, "ends_conversation", create=True,
                          side_effect=module.TransientGeminiError("slow")):
            self.assertFalse(self.agent.wants_to_end("thanks"))

    def test_phone_conversation_waits_for_a_sentence_already_started(self):
        self.agent.session_id = "session-one"
        self.agent.speech_backend = "meta_dat"
        self.agent.conversation_until = time.monotonic() + 1
        with patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value = io.BytesIO(b'{"status":"played"}')
            self.agent._send_feedback("session-one", "Done.")
        self.assertGreater(self.agent.conversation_until - time.monotonic(),
                           module.CONVERSATION_IDLE_SECONDS + 15)

    def test_progress_playback_does_not_start_idle_window(self):
        self.agent.session_id = "session-one"
        deadline = time.monotonic() + 100
        self.agent.conversation_until = deadline
        with patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value = io.BytesIO(b'{"status":"played"}')
            self.agent._send_feedback("session-one", "Checking now.", final=False)
        self.assertEqual(self.agent.conversation_until, deadline)
        self.assertFalse(json.loads(open_url.call_args.args[0].data)["final"])

    def test_end_conversation_clears_turns_without_changing_glasses_session(self):
        self.agent.start_conversation()
        self.agent.recent_turns.append(("Reachy status", "Reachy is awake."))
        session = self.agent.session_id
        with patch.object(self.agent, "_speak") as speak:
            self.agent.end_conversation()
        self.assertEqual(self.agent.session_id, session)
        self.assertFalse(self.agent.recent_turns)
        self.assertEqual(self.agent.conversation_until, 0)
        speak.assert_called_once()

    def test_phone_command_enables_spoken_feedback(self):
        with patch.object(self.agent, "_dispatch", return_value="Hello"), \
                patch.object(self.agent, "_speak") as speak:
            self.agent.handle_command("hello", epoch=self.agent.command_epoch, source="phone")
        speak.assert_called_once_with("Hello", audio=True)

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

    def test_identification_does_not_probe_status_before_follow_up(self):
        self.assertIsNone(self.agent.handle_transcript("what is this"))
        with patch.object(self.skill, "start", side_effect=AssertionError("status probe")):
            self.assertEqual("This robot is tonypi.", self.agent.handle_command(
                "what is this", epoch=self.agent.command_epoch, frame=b"jpeg frame"))
        self.assertFalse(self.skill.connected)
        self.assertEqual(self.captures, [])
        with patch.object(module, "get_json", return_value={"sessions": ["session-two"]}):
            self.assertEqual(self.agent.handle_command(
                "wave", epoch=self.agent.command_epoch, frame=b"jpeg frame"),
                "TonyPi would wave.")
        self.assertEqual(self.captures, [])
        self.assertEqual(self.router.calls[-1], ("wave", None, b"jpeg frame"))

    def test_visual_identification_can_continue_to_requested_status(self):
        identified = {"name": None}
        decision = {"name": "identify_device", "arguments": {}}
        result, _ = self.agent._apply_decision(
            decision, b"current frame", "status of this robot", threading.Event(),
            from_glasses=False, identified_target=identified,
        )
        self.assertEqual(result, "This robot is tonypi.")
        self.assertEqual(identified["name"], "tonypi")
        self.assertFalse(self.skill.connected)
        status, _ = self.agent._apply_decision(
            {"name": "tonypi_call_tool", "arguments": {
                "tool_name": "balance_status", "arguments": {},
            }}, b"current frame", "status of this robot", threading.Event(),
            from_glasses=False, identified_target=identified,
        )
        self.assertIn("TonyPi is balancing", status)
        self.assertTrue(self.skill.connected)

    def test_phone_transcript_runs_without_a_relay_control_session(self):
        with patch.object(module, "get_json", return_value={"sessions": []}), \
                patch.object(self.agent, "_speak"):
            reply = self.agent.handle_command(
                "connect TonyPi", epoch=self.agent.command_epoch, source="phone"
            )
        self.assertIn("TonyPi is balancing", reply)

    def test_unclear_image_never_connects_or_moves(self):
        self.router.target = "none"
        with patch.object(self.skill, "start") as connect, \
             patch.object(self.skill.tools, "call") as send:
            self.assertIn("Which robot do you mean?", self.agent.handle_command(
                "wave", epoch=self.agent.command_epoch, frame=b"unclear frame"))
            connect.assert_not_called()
            send.assert_not_called()

    def test_unnamed_robot_requires_frame_even_when_connected(self):
        self.agent.frame_capture = lambda session: (_ for _ in ()).throw(RuntimeError("no frame"))
        self.assertIn("Which robot", self.agent.handle_transcript("Hey Glasses, wave"))
        self.assertFalse(self.skill.connected)
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.assertTrue(self.skill.connected)
        self.agent.conversation_robot = None  # A connection alone never selects a robot.
        self.assertIn("Which robot", self.agent.handle_transcript("Hey Glasses, wave"))

    def test_invalid_action_is_rejected_before_connection(self):
        self.assertIsInstance(self.skill.execute("balanced_move", {"direction": "fly"}), ToolFailure)
        self.assertFalse(self.skill.connected)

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
        decision = {"name": "tonypi_call_tool", "arguments": {"tool_name": "do_action", "arguments": {"name": "wave"}}}
        with patch.object(self.skill.tools, "call") as send:
            result, frame = self.agent._apply_decision(
                decision, b"current frame", "wave", threading.Event(),
                from_glasses=False, identified_target={"name": None},
            )
        self.assertIn("identify", result.lower())
        self.assertIsNone(frame)
        send.assert_not_called()

    def test_unclear_robot_identification_asks_instead_of_acting(self):
        self.router.target = "none"
        decision = {"name": "identify_device", "arguments": {}}
        with patch.object(self.skill.tools, "call") as send:
            result, frame = self.agent._apply_decision(
                decision, b"current frame", "wave", threading.Event(), from_glasses=False,
            )
        self.assertIn("Which robot do you mean?", result)
        self.assertIsNone(frame)
        send.assert_not_called()

    def test_feedback_does_not_block_next_command(self):
        live_agent = module.VoiceAgent(self.router, self.skill, feedback=True)
        release = threading.Event()
        with patch.object(live_agent, "_send_feedback", side_effect=lambda *_, **__: release.wait(2)):
            start = time.monotonic()
            self.assertEqual(live_agent.handle_transcript("Hey Glasses, connect TonyPi"), "TonyPi is balancing (dry run).")
            self.assertEqual(live_agent.handle_transcript("Hey Glasses, TonyPi status"),
                             "TonyPi is balancing (dry run).")
            self.assertLess(time.monotonic() - start, 0.5)
            release.set()
            live_agent.feedback_queue.join()

    def test_glasses_hear_progress_before_final_reply(self):
        live_agent = module.VoiceAgent(self.router, self.skill, feedback=True)
        spoken = []
        with patch.object(module, "get_json", return_value={"sessions": ["session-one"]}), \
             patch.object(live_agent, "_send_feedback",
                          side_effect=lambda _session, text, *, final: spoken.append((text, final))):
            reply = live_agent.handle_command("wave", epoch=live_agent.command_epoch,
                                              source="phone", frame=b"jpeg frame")
            live_agent.feedback_queue.join()
        self.assertEqual(reply, "TonyPi would wave.")
        self.assertEqual(spoken, [("Let me check the camera to see which robot you mean.", False),
                                  ("Tony Pie would wave.", True)])

    def test_qwen_announces_the_camera_check_before_looking(self):
        rospug = RoSPugSkill("http://192.0.2.10:8765", dry_run=True)
        router = module.QwenRouter("http://localhost:8010/v1/chat/completions", "qwen-test")
        agent = module.VoiceAgent(router, [self.skill, rospug], feedback=False)
        order = []
        replies = {
            "scope": [{"content": '{"scope":"robot_view"}'}],
            "completion": [
                {"tool_calls": [{"id": "report", "function": {
                    "name": "report_robot", "arguments": '{"features":"white","target":"tonypi"}'}}]},
                {"tool_calls": [{"id": "status", "function": {
                    "name": "tonypi_call_tool",
                    "arguments": '{"tool_name":"balance_status","arguments":{}}'}}]},
                {"content": "TonyPi is balancing."},
            ],
        }

        def complete(_payload, _timeout, *, stage="completion"):
            order.append(stage)
            return replies[stage].pop(0)

        def photo():
            order.append("photo")
            return b"late photo"

        with patch.object(router, "_complete", side_effect=complete), \
             patch.object(rospug.tools, "read_skill", return_value="RoSPug"), \
             patch.object(agent, "_speak", side_effect=lambda text, **_: order.append(text)):
            agent.handle_command("what is the status of this robot", epoch=agent.command_epoch,
                                 source="phone", frame_wait=photo)
        self.assertEqual(order, [
            "scope", "Let me check the camera to see which robot you mean.", "photo",
            "completion", "completion", "completion", "TonyPi is balancing.",
        ])

    def follow_up(self, command, *, before="TonyPi status"):
        seen = []

        def route(text, _skills, *, current_robot=None, history, **_):
            seen.append(current_robot)
            if history:
                return {"answer": "Done."}
            return {"name": "tonypi_call_tool", "id": "call", "history": [],
                    "arguments": {"tool_name": "balance_status", "arguments": {}}}

        with patch.object(self.router, "route", side_effect=route), \
             patch.object(self.agent, "_execute", return_value="ok") as execute:
            self.agent.handle_command(before, epoch=self.agent.command_epoch)
            execute.reset_mock()
            seen.clear()
            self.agent.handle_command(command, epoch=self.agent.command_epoch)
        return seen[0], execute.called

    def test_follow_up_continues_with_the_named_robot(self):
        self.assertEqual(self.follow_up("make it wave"), ("tonypi", True))
        self.assertEqual(self.router.identified, [])

    def test_conversation_robot_is_forgotten_after_the_conversation(self):
        self.agent._discuss_robot("tonypi")
        with patch.object(self.agent, "_speak"):
            self.agent.end_conversation()
        self.assertIsNone(self.agent._current_robot())
        self.agent._discuss_robot("tonypi")
        self.agent.conversation_until = time.monotonic() - 1
        self.agent.command_from_transcript("Hey glasses, wave")
        self.assertIsNone(self.agent._current_robot())
        self.agent._discuss_robot("tonypi")
        self.agent.command_from_transcript("now bow")
        self.assertEqual(self.agent._current_robot(), "tonypi")

    def test_camera_identification_outranks_the_conversation_robot(self):
        result, _ = self.agent._apply_decision(
            {"name": "tonypi_call_tool", "arguments": {"tool_name": "balance_status", "arguments": {}}},
            None, "status of this robot", threading.Event(), from_glasses=False,
            identified_target={"name": "rospug"}, current_robot="tonypi")
        self.assertIn("Which robot", str(result))

    def test_named_robot_never_checks_the_camera(self):
        with patch.object(self.agent, "_speak") as speak:
            self.agent.handle_command("TonyPi status", epoch=self.agent.command_epoch,
                                      source="phone",
                                      frame_wait=lambda: self.fail("photo requested"))
        self.assertEqual(self.router.identified, [])
        speak.assert_called_once()

    def test_quick_tool_steps_only_speak_the_final_reply(self):
        tools = [
            {"type": "function", "name": name, "description": name,
             "parameters": {"type": "object", "properties": {}}}
            for name in ("read_timer", "read_setting")
        ]
        skill = SimpleNamespace(identifier="clock", tool_schemas=tools,
                                execute=Mock(side_effect=["Five minutes remain.", "Setting is on."]))
        route = Mock(side_effect=[
            {"name": "read_timer", "id": "one", "arguments": {},
             "progress": "The timer is already checked."},
            {"name": "read_setting", "id": "two", "arguments": {},
             "progress": "The timer has five minutes left. I'll check the setting."},
            {"answer": "Five minutes remain, and the setting is on."},
        ])
        agent = module.VoiceAgent(SimpleNamespace(route=route), skill, feedback=True)
        spoken = []
        with patch.object(module, "get_json", return_value={"sessions": ["session-one"]}), \
             patch.object(agent, "_send_feedback",
                          side_effect=lambda _session, text, *, final: spoken.append((text, final))):
            agent.handle_command("check both", epoch=agent.command_epoch, source="phone")
            agent.feedback_queue.join()
        self.assertEqual(spoken, [
            ("Five minutes remain, and the setting is on.", True),
        ])

    def test_slow_tool_speaks_one_short_update_before_the_reply(self):
        tool = {"type": "function", "name": "read_timer", "description": "Read",
                "parameters": {"type": "object", "properties": {}}}

        def slow(*_args, **_kwargs):
            time.sleep(0.6)
            return "Five minutes remain."

        skill = SimpleNamespace(identifier="clock", tool_schemas=[tool], execute=slow)
        route = Mock(side_effect=[{"name": "read_timer", "id": "one", "arguments": {}},
                                  {"answer": "Five minutes remain."}])
        agent = module.VoiceAgent(SimpleNamespace(route=route), skill, feedback=True)
        spoken = []
        with patch("progress.QUIET_SECONDS", 0.2), \
             patch.object(module, "get_json", return_value={"sessions": ["session-one"]}), \
             patch.object(agent, "_send_feedback",
                          side_effect=lambda _session, text, *, final: spoken.append((text, final))):
            agent.handle_command("check", epoch=agent.command_epoch, source="phone")
            agent.feedback_queue.join()
        self.assertEqual(spoken, [("Still working on it.", False), ("Five minutes remain.", True)])

    def test_spoken_reply_keeps_details_within_word_limit(self):
        message = ("RoSPug is reachable and online at IP `192.168.1.5:8765`. "
                   "Here is its live status:\n- **Navigation:** active and localized.\n" * 20)
        spoken = module.spoken_reply(message)
        self.assertLess(len(spoken.split()), 50)
        self.assertIn("Navigation: active and localized", spoken)
        self.assertNotIn("192.168.1.5", spoken)
        self.assertLessEqual(len(spoken), 300)
        self.assertEqual(module.spoken_reply("RoSPug is ready."), "RoSPug is ready.")
        self.assertEqual(module.spoken_reply("TonyPi is ready."), "Tony Pie is ready.")
        self.assertEqual(module.spoken_reply("RoSPug did not confirm nav_start: TimeoutError"),
                         "I couldn't confirm that action. Please try again.")
        report = ("Here's a summary of the last run:\n\nRun: five minutes\n\n"
                  "Lab Overview Busy\nThe lab was busy, with five people near the dock.\n"
                  "Equipment was active.")
        self.assertIn("The lab was busy, with five people near the dock.",
                      module.spoken_reply(report))

    def test_spoken_reply_caps_a_long_unspaced_status(self):
        spoken = module.spoken_reply('{"status":"' + "x" * 800 + '"}')
        self.assertLessEqual(len(spoken), 300)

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
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.router.route = Mock(return_value={
            "name": "tonypi_call_tool", "arguments": {"tool_name": "balanced_move", "arguments": {"direction": "forward"}},
            "id": "move-1", "history": [],
        })
        epoch = self.agent.command_epoch

        def send(name, arguments, cancel):
            if name == "balanced_move":
                moving.set()
                cancel.wait(2)
                return ToolFailure("Workflow stopped.")
            return "Stop requested."

        with patch.object(self.skill.tools, "call", side_effect=send) as sent:
            worker = threading.Thread(
                target=lambda: responses.append(self.agent.handle_transcript(
                    "Hey Glasses, move TonyPi forward")),
                daemon=True,
            )
            worker.start()
            self.assertTrue(moving.wait(2))
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, stop"), "Stop requested.")
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(responses, ["Stopped."])
            self.assertIsNone(self.agent.handle_command("move backward", epoch=epoch))
        actions = [call.args[0] for call in sent.call_args_list]
        self.assertEqual(actions, ["balanced_move", "stop_balanced_move"])
        self.router.route.assert_called_once()

    def test_workflow_halts_on_ambiguous_motion_failure(self):
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.router.route = Mock(return_value={
            "name": "tonypi_call_tool", "arguments": {"tool_name": "balanced_move", "arguments": {"direction": "forward"}},
            "id": "move-1", "history": [],
        })
        with patch.object(self.skill.tools, "call", return_value=ToolFailure("did not confirm")) as send:
            self.assertIn("did not confirm", self.agent.handle_transcript(
                "Hey Glasses, move TonyPi forward"))
        send.assert_called_once()
        self.router.route.assert_called_once()


class GeminiTests(unittest.TestCase):
    def setUp(self):
        # These tests script each model response; the closing check has its own tests.
        closing = patch.object(module.VoiceAgent, "wants_to_end", return_value=False)
        closing.start()
        self.addCleanup(closing.stop)

    def test_named_robot_ignores_attached_glasses_frame(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        response = {"steps": [{"type": "model_output", "content": [
            {"type": "text", "text": "TonyPi is available."},
        ]}]}
        with patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value = io.BytesIO(
                json.dumps(response).encode())
            module.GeminiRouter("test-key", "test-model").route(
                "TonyPi status", [skill], connected=None,
                frame=b"\xff\xd8photo\xff\xd9", glasses_available=True)
        payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual([part["type"] for part in payload["input"][-1]["content"]], ["text"])
        self.assertNotIn("request_camera_view", {tool["name"] for tool in payload["tools"]})

    def test_follow_up_keeps_tonypi_view_without_offering_unavailable_glasses_camera(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        router = module.GeminiRouter("test-key", "test-model")
        glasses_capture = Mock(side_effect=AssertionError("No glasses view is available"))
        agent = module.VoiceAgent(router, [skill], feedback=False, frame_capture=glasses_capture)
        responses = [
            {"steps": [{"type": "function_call", "name": "tonypi_call_tool",
                        "id": "camera-1", "arguments": {"tool_name": "camera_snapshot", "arguments": {}}}]},
            {"steps": [{"type": "model_output", "content": [
                {"type": "text", "text": "TonyPi sees a chair."},
            ]}]},
            {"steps": [{"type": "model_output", "content": [
                {"type": "text", "text": "I need a fresh view before moving toward the chair."},
            ]}]},
        ]
        with patch.object(module, "get_json", return_value={"sessions": []}), \
             patch.object(module, "record_event"), \
             patch.object(skill.tools, "call", return_value=ToolImageResult("Snapshot", b"tonypi-jpeg")), \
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
            {"steps": [{"type": "function_call", "name": "tonypi_call_tool",
                        "id": "camera-1", "arguments": {"tool_name": "camera_snapshot", "arguments": {}}}]},
            {"steps": [{"type": "model_output", "content": [
                {"type": "text", "text": "TonyPi sees a table."},
            ]}]},
        ]
        with patch.object(module, "get_json", return_value={}), \
             patch.object(module, "record_event"), \
             patch.object(skill.tools, "call", return_value=ToolImageResult("Snapshot", b"tonypi-jpeg")) as capture, \
             patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.side_effect = [
                io.BytesIO(json.dumps(response).encode()) for response in responses
            ]
            self.assertEqual(
                agent.handle_transcript("Hey Glasses, what does TonyPi see?"),
                "TonyPi sees a table.",
            )
            continued = json.loads(open_url.call_args_list[1].args[0].data)["input"]
        self.assertEqual(capture.call_args.args[0], "camera_snapshot")
        glasses_capture.assert_not_called()
        self.assertFalse(skill.connected)
        image = continued[-1]["result"][1]
        self.assertEqual(image["type"], "image")
        self.assertEqual(base64.b64decode(image["data"]), b"tonypi-jpeg")

    def test_tonypi_scan_delivers_all_frames_to_model(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        agent = module.VoiceAgent(module.GeminiRouter("test-key", "test-model"),
                                  [skill], feedback=False)
        responses = [
            {"steps": [{"type": "function_call", "name": "tonypi_call_tool",
                        "id": "scan-1", "arguments": {"tool_name": "look_around", "arguments": {}}}]},
            {"steps": [{"type": "model_output", "content": [{
                "type": "text", "text": "I see a chair to the left and a shelf to the right.",
            }]}]},
        ]
        with patch.object(module, "get_json", return_value={}), \
             patch.object(module, "record_event"), \
             patch.object(skill.tools, "call", return_value=ToolFramesResult("Views", tuple(
                 (f"TonyPi {label} view", f"frame-{index}".encode())
                 for index, label in enumerate(("left", "right", "up", "down", "center"))
             ))), patch.object(module, "urlopen") as open_url:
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

    def test_request_contains_command_image_actual_tools_and_high_thinking(self):
        response = io.BytesIO(json.dumps({"steps": [{
            "type": "function_call", "name": "tonypi_call_tool", "id": "wave-1",
            "arguments": {"tool_name": "do_action", "arguments": {"name": "wave"}},
        }]}).encode())
        with patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            result = module.GeminiRouter("test-key", "test-model").route(
                "wave", [TonyPiSkill("192.168.1.9", dry_run=True)],
                connected=None, frame=b"jpeg frame",
            )
            payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual(result["arguments"]["arguments"]["name"], "wave")
        content = payload["input"][0]["content"]
        self.assertEqual(content[0]["text"], "wave")
        self.assertEqual(content[1]["type"], "image")
        self.assertIn("identify_device", {tool["name"] for tool in payload["tools"]})
        self.assertIn("tonypi_call_tool", {tool["name"] for tool in payload["tools"]})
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
        self.assertEqual(robot.tools.base_url, "http://192.0.2.10:8085")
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
                {"name": "camera_snapshot", "id": "camera-1", "arguments": {}},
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
        self.assertEqual(execute.call_args.args[0]["name"], "camera_snapshot")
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
