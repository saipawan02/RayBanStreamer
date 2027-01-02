import threading
import time
import unittest
from unittest.mock import patch

import progress
from progress import STILL_WORKING, ProgressSpeaker, short_update


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.spoken = []
        self.cancel = threading.Event()
        for name, value in (("QUIET_SECONDS", 0.2), ("REPEAT_SECONDS", 30)):
            patcher = patch.object(progress, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def speaker(self):
        return ProgressSpeaker(self.spoken.append, self.cancel)

    def wait_for(self, count):
        deadline = time.monotonic() + 3
        while len(self.spoken) < count and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_quick_task_is_silent(self):
        with self.speaker() as speaker:
            speaker.update("Checking the timer.")
        time.sleep(0.4)
        self.assertEqual(self.spoken, [])

    def test_long_task_speaks_generic_update_once_per_repeat_gap(self):
        with self.speaker():
            self.wait_for(1)
            time.sleep(0.4)
        self.assertEqual(self.spoken, [STILL_WORKING])

    def test_long_task_prefers_latest_model_update(self):
        with self.speaker() as speaker:
            speaker.update("Checking the timer.")
            speaker.next_step()
            speaker.update("Moving the arm.")
            self.wait_for(1)
        self.assertEqual(self.spoken, ["Moving the arm."])

    def test_significant_change_is_immediate(self):
        with self.speaker() as speaker:
            speaker.update("That is Tony Pie.", significant=True)
            self.assertEqual(self.spoken, ["That is Tony Pie."])

    def test_cancelled_task_is_silent(self):
        with self.speaker() as speaker:
            self.cancel.set()
            speaker.update("Robot found.", significant=True)
            time.sleep(0.4)
        self.assertEqual(self.spoken, [])

    def test_updates_are_one_short_sentence(self):
        self.assertEqual(short_update("Found it. Now I will do more."), "Found it.")
        self.assertEqual(short_update("word " * 13), "")
