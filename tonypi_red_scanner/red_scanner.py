#!/usr/bin/env python3
"""Find a red ball with TonyPi's onboard camera and approach it."""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from urllib.error import URLError
from urllib.request import urlopen

import cv2
import numpy as np


@dataclass(frozen=True)
class Ball:
    center_x: float
    area_fraction: float
    direction: str


def find_red_ball(frame: np.ndarray, minimum_area: int) -> Ball | None:
    """Find the largest sufficiently round red region in the image."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array([0, 90, 70]), np.array([12, 255, 255]))
    mask |= cv2.inRange(hsv, np.array([168, 90, 70]), np.array([180, 255, 255]))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    candidates = []
    for contour in contours:
        area = cv2.contourArea(contour)
        perimeter = cv2.arcLength(contour, True)
        circularity = 4 * np.pi * area / perimeter**2 if perimeter else 0
        if area >= minimum_area and circularity >= 0.58:
            candidates.append((area, contour))
    if not candidates:
        return None

    area, contour = max(candidates, key=lambda item: item[0])
    moments = cv2.moments(contour)
    center = moments["m10"] / moments["m00"] if moments["m00"] else frame.shape[1] / 2
    frame_center = frame.shape[1] / 2
    direction = "left" if center < frame_center * 0.67 else "right" if center > frame_center * 1.33 else "center"
    return Ball(center / frame.shape[1], area / (frame.shape[0] * frame.shape[1]), direction)


def camera_frame(stream_url: str, timeout: float) -> np.ndarray:
    """Read one JPEG from the Watchtower-Lite multipart MJPEG response."""
    with urlopen(stream_url, timeout=timeout) as response:
        buffer = bytearray()
        while True:
            chunk = response.read(4096)
            if not chunk:
                raise RuntimeError("Camera stream ended before a frame arrived")
            buffer.extend(chunk)
            start = buffer.find(b"\xff\xd8")
            end = buffer.find(b"\xff\xd9", start + 2) if start >= 0 else -1
            if start >= 0 and end >= 0:
                frame = cv2.imdecode(np.frombuffer(buffer[start : end + 2], dtype=np.uint8), cv2.IMREAD_COLOR)
                if frame is not None:
                    return frame


def action(base_url: str, name: str, timeout: float) -> None:
    with urlopen(f"{base_url}/action/{name}", timeout=timeout) as response:
        if response.status >= 400:
            raise RuntimeError(f"TonyPi action returned HTTP {response.status}")


def scan(args: argparse.Namespace) -> int:
    control_url = f"http://{args.host}:{args.control_port}"
    stream_url = f"http://{args.host}:{args.camera_port}/stream"
    moved = False
    try:
        print("Searching for a red ball.", flush=True)
        ball = find_red_ball(camera_frame(stream_url, args.timeout), args.minimum_area)
        if not args.no_move:
            turns = 0
            while not ball and (args.steps == 0 or turns < args.steps):
                moved = True
                action(control_url, "turn_right", args.timeout)
                time.sleep(args.turn_seconds)
                action(control_url, "stand", args.timeout)
                time.sleep(args.settle_seconds)
                ball = find_red_ball(camera_frame(stream_url, args.timeout), args.minimum_area)
                turns += 1

        if not ball:
            print("I couldn't find a red ball after scanning.", flush=True)
            return 1
        print(f"Red ball found {ball.direction}; approaching.", flush=True)
        if args.no_move:
            print("View check only; TonyPi did not move.", flush=True)
            return 0

        for _ in range(args.max_approach_steps):
            if ball.area_fraction >= args.stop_area_fraction:
                print("I'm next to the red ball. Standing still.", flush=True)
                return 0
            moved = True
            if ball.center_x < 0.42:
                action(control_url, "turn_left", args.timeout)
                time.sleep(args.turn_seconds)
            elif ball.center_x > 0.58:
                action(control_url, "turn_right", args.timeout)
                time.sleep(args.turn_seconds)
            else:
                action(control_url, "forward", args.timeout)
                time.sleep(args.forward_seconds)
            action(control_url, "stand", args.timeout)
            time.sleep(args.settle_seconds)
            ball = find_red_ball(camera_frame(stream_url, args.timeout), args.minimum_area)
            if not ball:
                print("I lost sight of the red ball; stopping to avoid moving blindly.", flush=True)
                return 1

        print("I reached the approach limit. Standing still near the red ball.", flush=True)
        return 1
    except (OSError, URLError, RuntimeError, cv2.error) as error:
        print(f"Red ball search failed: {error}", file=sys.stderr)
        return 2
    finally:
        if moved:
            try:
                action(control_url, "stand", args.timeout)
            except (OSError, URLError, RuntimeError):
                print("Warning: could not send the final stand action.", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="TonyPi host (default: this robot)")
    parser.add_argument("--camera-port", type=int, default=8081)
    parser.add_argument("--control-port", type=int, default=8082)
    parser.add_argument("--steps", type=int, default=0,
                        help="Maximum scan turns; 0 searches until a ball is found")
    parser.add_argument("--turn-seconds", type=float, default=0.8)
    parser.add_argument("--forward-seconds", type=float, default=0.45)
    parser.add_argument("--settle-seconds", type=float, default=0.4)
    parser.add_argument("--minimum-area", type=int, default=180)
    parser.add_argument("--stop-area-fraction", type=float, default=0.16,
                        help="Stop when the ball covers this fraction of the image")
    parser.add_argument("--max-approach-steps", type=int, default=20)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--no-move", action="store_true", help="Detect in the current view only")
    args = parser.parse_args()
    if (args.steps < 0 or args.max_approach_steps < 1 or args.turn_seconds < 0
            or args.forward_seconds <= 0 or args.settle_seconds < 0 or args.minimum_area < 1
            or not 0 < args.stop_area_fraction < 1):
        parser.error("invalid steps, timing, minimum area, or stop-area-fraction value")
    return scan(args)


if __name__ == "__main__":
    raise SystemExit(main())
