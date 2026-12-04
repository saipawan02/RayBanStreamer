"""Vision matching and camera session checks."""
import io
import json
import unittest
from unittest.mock import patch

import vision
from skills.tonypi.skill import TonyPiSkill


class VisionTests(unittest.TestCase):
    def test_match_requires_exact_registered_identifier(self):
        skill = TonyPiSkill("192.168.1.9", dry_run=True)
        matcher = vision.VisionMatcher("test-key", "test-model")
        response = io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [
            {"text": "tonypi"}
        ]}}]}).encode())
        with patch.object(vision, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            self.assertIs(matcher.identify(b"jpeg frame", [skill]), skill)
        request = open_url.call_args.args[0]
        self.assertIn("test-model:generateContent", request.full_url)
        image = json.loads(request.data)["contents"][0]["parts"][1]["inline_data"]
        self.assertEqual(image["mime_type"], "image/jpeg")

    def test_capture_rejects_other_session_before_opening_rtsp(self):
        response = io.BytesIO(json.dumps({"sessions": ["another-session"]}).encode())
        with patch.object(vision, "urlopen") as open_url, patch.object(vision.subprocess, "run") as run:
            open_url.return_value.__enter__.return_value = response
            with self.assertRaises(RuntimeError):
                vision.capture_frame("current-session")
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
