"""Test TonyPi's camera-to-movement loop with synthetic frames and motor calls."""

import unittest
from io import BytesIO
from threading import Event
from unittest.mock import Mock, patch

import cv2
import numpy as np

from skills.tonypi.target_approach import (
    ObservationError, Target, TargetNavigator, TargetSettings, detect_target, snapshot_jpeg,
)
from workflow import ToolFailure


class SnapshotTests(unittest.TestCase):
    def test_extracts_one_jpeg_from_mjpeg_stream(self):
        with patch("skills.tonypi.target_approach.urlopen", return_value=BytesIO(
            b"--mjpgframe\r\nContent-Type: image/jpeg\r\n\r\n"
            b"\xff\xd8frame\xff\xd9\r\n--mjpgframe\r\n\xff\xd8next\xff\xd9"
        )):
            self.assertEqual(snapshot_jpeg("http://robot:8081/stream"), b"\xff\xd8frame\xff\xd9")

    def test_retries_when_first_stream_stalls(self):
        stream = BytesIO(b"--mjpgframe\r\n\xff\xd8frame\xff\xd9")
        with patch("skills.tonypi.target_approach.urlopen", side_effect=[TimeoutError(), stream]) as open_url:
            self.assertEqual(snapshot_jpeg("http://robot:8081/stream"), b"\xff\xd8frame\xff\xd9")
        self.assertEqual(open_url.call_count, 2)


def frame(*balls: tuple[int, int, int]) -> np.ndarray:
    image = np.zeros((240, 320, 3), dtype=np.uint8)
    for x, y, radius in balls:
        cv2.circle(image, (x, y), radius, (0, 0, 255), -1)
    return image


class FastEvent(Event):
    def wait(self, timeout=None):
        return self.is_set()


def marker_frame(x: int, width: int) -> np.ndarray:
    image = frame()
    cv2.rectangle(image, (x - width // 2, 98), (x + width // 2, 140), (255, 0, 0), -1)
    return image


class TargetApproachTests(unittest.TestCase):
    def setUp(self):
        self.robot = Mock(connected=True, dry_run=False)
        self.robot.robot_action.return_value = "Body command accepted."
        self.head = Mock()
        self.head.execute.return_value = "Head command accepted."
        self.cancel = FastEvent()

    def approach(self, images, *, width=56, color="red", shape="round"):
        self.capture = Mock(side_effect=images)
        settings = TargetSettings((Target("demo target", color, shape, width),))
        return TargetNavigator(settings, self.robot, self.head, self.capture)

    def test_steers_then_advances_and_confirms_arrival(self):
        nav = self.approach([
            frame((96, 120, 12)), frame((153, 120, 13)),
            frame((157, 120, 20)), frame((158, 120, 30)), frame((159, 120, 30)),
        ])
        reply = nav.execute("tonypi_approach_target", {"target": "demo target"}, self.cancel)
        self.assertIn("calibrated gap", reply)
        self.head.execute.assert_called_once_with(
            "tonypi_set_head", {"pan": 1500, "tilt": 1500}, self.cancel,
        )
        self.assertEqual(
            [call.args[0] for call in self.robot.robot_action.call_args_list],
            ["stand", "turn_left", "forward", "forward"],
        )
        self.assertEqual(self.capture.call_count, 5)

    def test_losing_the_ball_prevents_another_move(self):
        nav = self.approach([frame((160, 120, 12)), frame()])
        self.assertIsInstance(nav.execute(
            "tonypi_approach_target", {"target": "demo target"}, self.cancel,
        ), ToolFailure)
        self.assertEqual([call.args[0] for call in self.robot.robot_action.call_args_list],
                         ["stand", "forward"])

    def test_duplicate_frame_prevents_another_move(self):
        stale = frame((160, 120, 12))
        nav = self.approach([stale, stale.copy()])
        reply = nav.execute("tonypi_approach_target", {"target": "demo target"}, self.cancel)
        self.assertIsInstance(reply, ToolFailure)
        self.assertIn("didn't change", reply)
        self.assertEqual(self.robot.robot_action.call_count, 2)

    def test_ambiguous_or_cropped_ball_is_rejected(self):
        ball = Target("red ball", "red", "round")
        with self.assertRaisesRegex(ObservationError, "more than one"):
            detect_target(frame((90, 120, 18), (215, 120, 17)), ball)
        with self.assertRaisesRegex(ObservationError, "don't see a clear"):
            detect_target(frame((310, 120, 20)), ball)

    def test_no_motion_before_calibration(self):
        nav = self.approach([], width=None)
        reply = nav.execute("tonypi_approach_target", {"target": "demo target"}, self.cancel)
        self.assertIn("tonypi_calibrate_target", reply)
        self.robot.robot_action.assert_not_called()
        self.head.execute.assert_not_called()
        self.capture.assert_not_called()

    def test_measured_stop_width_enables_later_approach_without_moving_during_measurement(self):
        capture = Mock(side_effect=[
            frame((160, 120, 28)),
            frame((160, 120, 12)), frame((160, 120, 20)),
            frame((160, 120, 30)), frame((160, 120, 30)),
        ])
        nav = TargetNavigator(TargetSettings(), self.robot, self.head, capture)
        target = {"color": "red", "shape": "round"}
        measured = nav.execute(
            "tonypi_calibrate_target", {**target, "at_stop_distance": True}, self.cancel,
        )
        self.assertIn("Measured", measured)
        self.robot.robot_action.assert_not_called()
        self.assertIsNone(TargetSettings().resolve(target).stop_width)
        self.assertIn("calibrated gap", nav.execute("tonypi_approach_target", target, self.cancel))
        self.assertEqual(
            [call.args[0] for call in self.robot.robot_action.call_args_list],
            ["stand", "forward", "forward"],
        )

    def test_measurement_requires_explicit_stop_distance_confirmation(self):
        nav = self.approach([], width=None)
        reply = nav.execute(
            "tonypi_calibrate_target", {"color": "red", "shape": "round"}, self.cancel,
        )
        self.assertIsInstance(reply, ToolFailure)
        self.capture.assert_not_called()
        self.robot.robot_action.assert_not_called()

    def test_cancel_while_observing_prevents_motion(self):
        def capture():
            self.cancel.set()
            return frame((161, 120, 12))

        settings = TargetSettings((Target("red ball", "red", "round", 56),))
        nav = TargetNavigator(settings, self.robot, self.head, capture)
        self.assertIsInstance(nav.execute(
            "tonypi_approach_target", {"target": "red ball"}, self.cancel,
        ), ToolFailure)
        self.assertEqual([call.args[0] for call in self.robot.robot_action.call_args_list], ["stand"])

    def test_rectangular_target_uses_the_same_controller(self):
        nav = self.approach(
            [marker_frame(222, 26), marker_frame(163, 30), marker_frame(161, 45),
             marker_frame(159, 58), marker_frame(159, 58)],
            color="blue", shape="rectangular",
        )
        reply = nav.execute("tonypi_approach_target", {"color": "blue", "shape": "rectangular"}, self.cancel)
        self.assertIn("calibrated gap", reply)
        self.assertEqual([call.args[0] for call in self.robot.robot_action.call_args_list],
                         ["stand", "turn_right", "forward", "forward"])

    def test_other_target_does_not_inherit_legacy_stop_width(self):
        settings = TargetSettings.from_settings({"TONYPI_BALL_STOP_WIDTH_PX": "56"})
        self.assertEqual(settings.resolve({"target": "red ball"}).stop_width, 56)
        self.assertIsNone(settings.resolve({"color": "blue", "shape": "rectangular"}).stop_width)
