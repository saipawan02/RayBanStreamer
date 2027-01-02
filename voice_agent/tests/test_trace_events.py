"""Control Room traces include a complete tool exchange."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent import VoiceAgent


class TraceEventsTests(unittest.TestCase):
    def test_tool_arguments_result_and_reply_share_run(self):
        skill = SimpleNamespace(
            identifier="timer", instructions="Read timer.",
            tool_schemas=[{"type": "function", "name": "read_timer",
                           "description": "Read timer", "parameters": {
                               "type": "object", "properties": {
                                   "unit": {"type": "string"}}, "required": ["unit"]}}],
            execute=Mock(return_value="Five minutes remain."),
        )
        router = Mock()
        router.route.side_effect = [
            {"name": "read_timer", "id": "call-1", "arguments": {"unit": "minutes"},
             "history": [], "progress": "Checking the timer."},
            {"answer": "There are five minutes left."},
        ]
        agent = VoiceAgent(router, [skill], feedback=False)
        events = []
        with patch("agent.get_json", return_value={"sessions": []}), \
             patch("agent.record_event", side_effect=lambda kind, data: events.append((kind, data))):
            reply = agent.handle_text("How long is left?")
        self.assertEqual(reply, "There are five minutes left.")
        started = next(data for kind, data in events if kind == "workflow_started")
        call = next(data for kind, data in events if kind == "tool_call")
        finished = next(data for kind, data in events if kind == "tool_finished")
        response = next(data for kind, data in events if kind == "response")
        progress = next(data for kind, data in events if kind == "workflow_progress")
        self.assertEqual(call["arguments"], {"unit": "minutes"})
        self.assertEqual(finished["result"], "Five minutes remain.")
        self.assertEqual(response["text"], reply)
        self.assertEqual(progress["text"], "Checking the timer.")
        self.assertEqual({started["run_id"], call["run_id"], finished["run_id"],
                          response["run_id"]}, {started["run_id"]})


if __name__ == "__main__":
    unittest.main()
