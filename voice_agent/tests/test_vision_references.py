"""Labeled reference images for robot identification."""

import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from vision_references import reference_parts


class VisionReferenceTests(unittest.TestCase):
    def test_loads_only_registered_visual_images(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "reachy_mini.jpg").write_bytes(b"\xff\xd8reachy\xff\xd9")
            Path(directory, "other.jpg").write_bytes(b"\xff\xd8other\xff\xd9")
            skills = [
                SimpleNamespace(identifier="reachy-mini", visually_identifiable=True,
                                visual_reference="reachy_mini"),
                SimpleNamespace(identifier="other", visually_identifiable=False,
                                visual_reference="other"),
            ]
            with patch("vision_references.REFERENCE_DIR", Path(directory)):
                parts = reference_parts(skills)
        self.assertEqual(parts[0]["text"], "Labeled reference image of reachy-mini:")
        self.assertEqual(base64.b64decode(parts[1]["data"]), b"\xff\xd8reachy\xff\xd9")
        self.assertEqual(len(parts), 2)

    def test_skips_missing_and_invalid_images(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "rospug.jpg").write_bytes(b"not a JPEG")
            skill = SimpleNamespace(identifier="rospug", visually_identifiable=True,
                                    visual_reference="rospug")
            with patch("vision_references.REFERENCE_DIR", Path(directory)):
                self.assertEqual(reference_parts([skill]), [])


if __name__ == "__main__":
    unittest.main()
