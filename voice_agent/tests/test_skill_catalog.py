"""New packages reach the prompt and live service inventory without routing edits."""

import json
import unittest
from types import SimpleNamespace
from urllib.request import urlopen

from prompt import SYSTEM_PROMPT, named_visual_targets, skill_catalog
from skills.reachy_mini.skill import ReachyMiniSkill
from skills.rospug.skill import RoSPugSkill
from skills.tonypi.skill import TonyPiSkill
from text_input import serve_text_commands


class SkillCatalogTests(unittest.TestCase):
    def test_new_skill_includes_ownership_and_instructions(self):
        skill = SimpleNamespace(identifier="new_device", description="Measures light",
                                context="offline", instructions="Read before measuring.",
                                tool_schemas=[{"name": "new_device_measure"}])
        catalog = skill_catalog([skill])
        for value in ("new_device", "Measures light", "offline",
                      "Read before measuring.", "new_device_measure"):
            self.assertIn(value, catalog)
        self.assertNotIn("tonypi", SYSTEM_PROMPT.lower())
        self.assertNotIn("rospug", SYSTEM_PROMPT.lower())

    def test_visual_appearance_is_available_to_identification(self):
        skill = SimpleNamespace(identifier="reachy-mini", description="Control Reachy",
                                visual_description="Two black eyes in a white head",
                                visually_identifiable=True, context="available",
                                instructions="Read status", tool_schemas=[])
        self.assertIn("Visual appearance: Two black eyes in a white head",
                      skill_catalog([skill]))

    def test_named_robot_target_is_found_without_selecting_a_tool(self):
        robots = [
            SimpleNamespace(identifier="tonypi", vision_tools={"robot_action"},
                            target_aliases=("tonypi", "tony pie")),
            SimpleNamespace(identifier="rospug", visually_identifiable=True),
        ]
        self.assertEqual(named_visual_targets("What can TonyPi do?", robots), ("tonypi",))
        self.assertEqual(named_visual_targets("Ask Tony Pie to wave", robots), ("tonypi",))
        self.assertEqual(named_visual_targets("Look at this robot", robots), ())

    def test_observed_speech_variants_name_the_robot(self):
        robots = [RoSPugSkill, ReachyMiniSkill, TonyPiSkill]
        for request, target in (
            ("What is the status of rossburg?", "rospug"),
            ("Make rosper go to printer corner", "rospug"),
            ("Tell me about rospag", "rospug"),
            ("Put richie to sleep", "reachy-mini"),
            ("Status of richimini", "reachy-mini"),
            ("Can Tony Pie wave?", "tonypi"),
        ):
            with self.subTest(request):
                self.assertEqual(named_visual_targets(request, robots), (target,))

    def test_service_inventory_and_duplicate_bind(self):
        agent = SimpleNamespace(skills=[SimpleNamespace(
            identifier="new_device", tool_schemas=[{"name": "new_device_measure"}],
        )])
        with serve_text_commands(agent, port=0) as port:
            with urlopen(f"http://127.0.0.1:{port}/health") as response:
                status = json.load(response)
            self.assertGreater(status["pid"], 0)
            self.assertEqual(status["skills"][0]["tools"], ["new_device_measure"])
            with self.assertRaises(RuntimeError):
                with serve_text_commands(agent, port=port):
                    self.fail("Duplicate command server started")
