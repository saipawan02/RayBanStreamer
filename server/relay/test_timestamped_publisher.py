"""Regression for the relay's shared audio/video timestamp timeline."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import av

from timestamped_publisher import TimestampedPublisher


class TimestampedPublisherTests(unittest.TestCase):
    def test_video_only_publishes_without_waiting_for_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "source.h265"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10", "-t", "1",
                "-c:v", "libx265", "-preset", "ultrafast",
                "-x265-params", "log-level=error:keyint=10:bframes=0",
                "-f", "hevc", str(raw),
            ], check=True, capture_output=True)
            with av.open(str(raw), format="hevc") as source:
                packets = [bytes(packet) for packet in source.demux(video=0) if packet.size]
            output = root / "video.flv"
            publisher = TimestampedPublisher("video-only", 48000, str(output),
                                             root / "ffmpeg.log", video_only=True)
            try:
                for index, packet in enumerate(packets):
                    publisher.push(1, 1_000_000 + index * 100_000, packet)
                self.assertIsNotNone(publisher.process)
            finally:
                publisher.close()
            with av.open(str(output)) as result:
                self.assertEqual([stream.type for stream in result.streams], ["video"])
                self.assertGreater(sum(1 for _ in result.decode(video=0)), 0)

    def test_original_offset_survives_mux_and_ffmpeg_transcode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw_video = root / "source.h265"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10", "-t", "1",
                "-c:v", "libx265", "-preset", "ultrafast",
                "-x265-params", "log-level=error:keyint=10:bframes=0",
                "-f", "hevc", str(raw_video),
            ], check=True, capture_output=True)
            with av.open(str(raw_video), format="hevc") as source:
                video_packets = [bytes(packet) for packet in source.demux(video=0)
                                 if packet.size]
            output = root / "synced.flv"
            publisher = TimestampedPublisher(
                "test-session", 48000, str(output), root / "ffmpeg.log",
            )
            audio = b"\x00\x00" * 4800
            try:
                for index, video in enumerate(video_packets):
                    gap_us = 200_000 if index >= 5 else 0
                    publisher.push(2, 1_000_000 + index * 100_000 + gap_us, audio)
                    publisher.push(1, 1_300_000 + index * 100_000, video)
            finally:
                publisher.close()
            probe = subprocess.run([
                "ffprobe", "-v", "error", "-show_entries",
                "stream=codec_type,start_time", "-of", "json", str(output),
            ], check=True, capture_output=True, text=True)
            streams = {entry["codec_type"]: entry
                       for entry in json.loads(probe.stdout)["streams"]}
            self.assertEqual(set(streams), {"video", "audio"})
            self.assertAlmostEqual(
                float(streams["video"]["start_time"]) - float(streams["audio"]["start_time"]),
                0.3, delta=0.06,
            )
            audio_probe = subprocess.run([
                "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_packets",
                "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(output),
            ], check=True, capture_output=True, text=True)
            audio_times = [float(value) for value in audio_probe.stdout.splitlines() if value]
            self.assertGreater(audio_times[-1] - audio_times[0], 1.1)

    def test_audio_uses_sample_clock_for_regressions_and_source_clock_for_gaps(self):
        with tempfile.TemporaryDirectory() as directory:
            publisher = TimestampedPublisher(
                "test-session", 48000, str(Path(directory) / "unused.flv"),
                Path(directory) / "ffmpeg.log",
            )
            publisher.push(2, 1_000_000, b"\x00\x00" * 4800)
            publisher.push(2, 999_000, b"\x00\x00" * 4800)
            self.assertEqual(publisher.last_pts[2], 1_100_000)
            self.assertEqual(publisher.audio_samples, 9600)
            self.assertEqual(publisher.audio_timestamp_jitter, 1)
            publisher.push(2, 1_250_000, b"\x00\x00" * 4800)
            self.assertEqual(publisher.last_pts[2], 1_230_000)

    def test_nonmonotonic_video_timestamps_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            publisher = TimestampedPublisher(
                "test-session", 48000, str(Path(directory) / "unused.flv"),
                Path(directory) / "ffmpeg.log",
            )
            publisher.push(1, 1_000_000, b"\x00\x00")
            with self.assertRaisesRegex(ValueError, "Nonmonotonic"):
                publisher.push(1, 999_000, b"\x00\x00")

    def test_waiting_for_camera_keeps_only_recent_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            publisher = TimestampedPublisher(
                "test-session", 48000, str(Path(directory) / "unused.flv"),
                Path(directory) / "ffmpeg.log",
            )
            audio = b"\x00\x00" * 960
            for index in range(500):
                self.assertFalse(publisher.push(2, 1_000_000 + index * 20_000, audio))
            self.assertLessEqual(publisher.pending_bytes, 202 * len(audio))
            self.assertGreater(publisher.first_pts[2], 8_000_000)
            self.assertIsNone(publisher.process)

    def test_audio_clock_tracks_source_when_samples_are_dropped(self):
        with tempfile.TemporaryDirectory() as directory:
            publisher = TimestampedPublisher(
                "test-session", 48000, str(Path(directory) / "unused.flv"),
                Path(directory) / "ffmpeg.log",
            )
            audio = b"\x00\x00" * 960
            for index in range(6000):
                raw_pts = 1_000_000 + index * 20_200
                publisher.push(2, raw_pts, audio)
            self.assertLessEqual(raw_pts - publisher.last_pts[2], 20_000)
            self.assertGreater(publisher.audio_timestamp_jitter, 0)
