"""Camera session and latest-frame freshness checks."""

import io
import json
import threading
import time
import unittest
from unittest.mock import patch

import vision


class FrameTests(unittest.TestCase):
    def test_capture_rejects_other_session_before_opening_rtsp(self):
        response = io.BytesIO(json.dumps({"sessions": ["another-session"]}).encode())
        with patch.object(vision, "urlopen") as open_url, patch.object(vision.subprocess, "run") as run:
            open_url.return_value.__enter__.return_value = response
            with self.assertRaises(RuntimeError):
                vision.capture_frame("current-session")
            run.assert_not_called()

    def test_cache_rejects_wrong_session_and_old_frame(self):
        cache = object.__new__(vision.FrameCache)
        cache.lock = threading.Lock()
        cache.session_id = "session-one"
        cache.frame = b"jpeg"
        cache.max_age = 1.5
        cache.received_at = time.monotonic()
        with patch.object(cache, "_media_session", return_value="session-one"):
            self.assertEqual(cache.get("session-one"), b"jpeg")
            with self.assertRaises(RuntimeError):
                cache.get("session-two")
            cache.received_at -= 2
            with self.assertRaises(RuntimeError):
                cache.get("session-one")


if __name__ == "__main__":
    unittest.main()
