"""Phone speech must retain the voice wake gate and priority stop behavior."""
import json
import base64
import time
import unittest
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen

from agent import VoiceAgent
from text_input import serve_text_commands


class PhoneTranscriptTests(unittest.TestCase):
    def make_agent(self):
        agent = SimpleNamespace(skills=[], speech_mode="agent", command_epoch=0,
                                wake_until=0, wake_prefix_until=0,
                                conversation_until=0, wake_only_pending=False,
                                handle_command=Mock(), request_stop=Mock(),
                                start_conversation=Mock(), end_conversation=Mock(),
                                wants_to_end=Mock(return_value=False),
                                _refresh_session=Mock())
        agent.command_from_transcript = lambda text: VoiceAgent.command_from_transcript(agent, text)
        return agent

    def post(self, port, text, identifier, image=None):
        payload = {"text": text, "id": identifier}
        if image is not None:
            payload["image_jpeg"] = base64.b64encode(image).decode()
        request = Request(f"http://127.0.0.1:{port}/transcript",
                          data=json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json"})
        with urlopen(request) as response:
            return json.load(response)

    @patch("text_input.record_event")
    def test_background_speech_is_logged_but_not_executed(self, event):
        agent = self.make_agent()
        with serve_text_commands(agent, port=0) as port:
            self.assertEqual(self.post(port, "move forward", "one")["status"], "waiting_for_wake")
        agent.handle_command.assert_not_called()
        self.assertEqual(event.call_args.args[0], "transcript")

    @patch("text_input.record_event")
    def test_wake_photo_reaches_command(self, event):
        agent = self.make_agent()
        image = b"\xff\xd8photo\xff\xd9"
        with serve_text_commands(agent, port=0) as port:
            self.assertEqual(self.post(port, "Hey glasses, hi", "photo", image)["status"],
                             "accepted")
            deadline = time.monotonic() + 1
            while not agent.handle_command.called and time.monotonic() < deadline:
                time.sleep(0.01)
        agent.handle_command.assert_called_once_with("hi", epoch=0, source="phone", frame=image)

    @patch("text_input.record_event")
    def test_wake_only_prompts_and_follow_up_uses_its_own_photo(self, event):
        agent = self.make_agent()
        image = b"\xff\xd8follow-up\xff\xd9"
        with serve_text_commands(agent, port=0) as port:
            self.assertEqual(self.post(port, "Hey glasses", "wake")["status"],
                             "conversation_open")
            agent.start_conversation.assert_called_once()
            self.assertEqual(self.post(port, "What is this robot?", "follow", image)["status"],
                             "accepted")
            deadline = time.monotonic() + 1
            while not agent.handle_command.called and time.monotonic() < deadline:
                time.sleep(0.01)
        agent.handle_command.assert_called_once_with(
            "What is this robot?", epoch=0, source="phone", frame=image)

    @patch("text_input.record_event")
    def test_follow_up_expires_without_a_new_wake(self, event):
        agent = self.make_agent()
        with serve_text_commands(agent, port=0) as port:
            self.post(port, "Hey glasses", "wake")
            agent.conversation_until = time.monotonic() - 1
            agent.wake_until = 0
            self.assertEqual(self.post(port, "Move forward", "late")["status"],
                             "waiting_for_wake")
        agent.handle_command.assert_not_called()

    @patch("text_input.record_event")
    def test_thanks_closes_only_the_voice_conversation(self, event):
        agent = self.make_agent()
        def close():
            agent.conversation_until = 0
            agent.wake_until = 0
        agent.end_conversation.side_effect = close
        agent.wants_to_end.side_effect = lambda text: text == "Thank you!"
        with serve_text_commands(agent, port=0) as port:
            self.assertEqual(self.post(port, "Hey glasses", "wake")["status"],
                             "conversation_open")
            self.assertEqual(self.post(port, "Thank you!", "thanks")["status"],
                             "conversation_closed")
            self.assertEqual(self.post(port, "Reachy status", "ignored")["status"],
                             "waiting_for_wake")
            self.assertEqual(self.post(port, "Hey glasses, Reachy status", "again")["status"],
                             "accepted")
        agent.end_conversation.assert_called_once()

    @patch("text_input.record_event")
    def test_stop_never_waits_for_the_closing_check(self, event):
        agent = self.make_agent()
        checking, release = Event(), Event()

        def slow_check(_text):
            checking.set()
            release.wait(3)
            return False

        agent.wants_to_end.side_effect = slow_check
        with serve_text_commands(agent, port=0) as port:
            self.post(port, "Hey glasses", "wake")
            sender = Thread(target=self.post, args=(port, "wave", "slow"))
            sender.start()
            self.assertTrue(checking.wait(2))
            started = time.monotonic()
            self.post(port, "Hey glasses stop", "stop")
            self.assertLess(time.monotonic() - started, 1)
            release.set()
            sender.join()
        agent.request_stop.assert_called_once()

    @patch("text_input.record_event")
    def test_late_photo_reaches_visual_request(self, event):
        agent = self.make_agent()
        image = b"\xff\xd8photo\xff\xd9"
        received = []
        def handle(command, **kwargs):
            received.append((command, kwargs["frame_wait"]()))
        agent.handle_command.side_effect = handle
        with serve_text_commands(agent, port=0) as port:
            self.assertEqual(self.post(port, "Hey glasses, what is this?", "late")["status"],
                             "accepted")
            request = Request(f"http://127.0.0.1:{port}/frame",
                              data=json.dumps({"id": "late", "image_jpeg":
                                               base64.b64encode(image).decode()}).encode(),
                              headers={"Content-Type": "application/json"})
            with urlopen(request) as response:
                self.assertEqual(response.status, 202)
            deadline = time.monotonic() + 1
            while not received and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(received, [("what is this?", image)])

    @patch("text_input.record_event")
    def test_wake_command_runs_once_when_delivery_is_duplicated(self, event):
        agent = self.make_agent()
        with serve_text_commands(agent, port=0) as port:
            self.assertEqual(self.post(port, "Hey glasses, hi", "one")["status"], "accepted")
            self.assertEqual(self.post(port, "Hey glasses, hi", "one")["status"], "duplicate")
            deadline = time.monotonic() + 1
            while not agent.handle_command.called and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(agent.handle_command.call_args.args, ("hi",))
        self.assertEqual(agent.handle_command.call_args.kwargs["source"], "phone")
        self.assertIsNone(agent.handle_command.call_args.kwargs["frame_wait"]())

    @patch("text_input.record_event")
    def test_stop_bypasses_command_worker(self, event):
        agent = self.make_agent()
        with serve_text_commands(agent, port=0) as port:
            self.post(port, "Stop robot", "stop")
        agent.request_stop.assert_called_once_with(background=True)
        agent.handle_command.assert_not_called()

    @patch("text_input.record_event")
    def test_wake_after_background_speech_discards_the_prefix(self, event):
        agent = self.make_agent()
        with serve_text_commands(agent, port=0) as port:
            self.post(port, "Cricket commentary. Hey glasses, hi.", "combined")
            deadline = time.monotonic() + 1
            while not agent.handle_command.called and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(agent.handle_command.call_args.args, ("hi.",))
        self.assertEqual(agent.handle_command.call_args.kwargs["source"], "phone")
