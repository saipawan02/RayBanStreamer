"""Acoustic activation, segmentation and cancellation without model downloads."""
import unittest
from queue import Queue
from unittest.mock import Mock
from unittest.mock import patch
from types import SimpleNamespace
import time

import numpy as np

from speech import RelativeSpeechLevel, WakeWhisper, command_tail


class SpeechTests(unittest.TestCase):
    def test_wake_audio_trim_retains_following_command(self):
        wake = np.full(16000, 1, dtype=np.float32)
        command = np.full(8000, 2, dtype=np.float32)
        tail = command_tail([wake, command], [0.2, 0.92], 24000)
        np.testing.assert_array_equal(tail, command)

    def test_idle_and_wake_alone_do_not_start_whisper(self):
        speech = self.make_speech()
        speech.detector.is_ready.side_effect = [True, False]
        speech.detector.get_result.return_value = "wake"
        speech.feed(bytes(4000))
        self.assertTrue(speech.jobs.empty())

    def test_silence_is_rejected_before_decoder(self):
        speech = self.make_speech()
        speech.beam_size = 1
        speech.model = Mock()
        speech.jobs = Queue()
        speech.jobs.put((np.zeros(16000, dtype=np.float32), speech.generation,
                         time.monotonic(), 0.8, "test"))
        speech.jobs.put(None)
        with patch("faster_whisper.vad.get_speech_timestamps", return_value=[]):
            speech._transcribe()
        speech.model.transcribe.assert_not_called()
        self.assertEqual(speech.emit.call_args.args[1]["outcome"], "no_speech")

    def test_timing_and_transcript_include_completed_lazy_decoding(self):
        speech = self.make_speech()
        speech.test_mode, speech.beam_size = True, 1
        speech.model = Mock()
        speech.model.transcribe.return_value = (iter([SimpleNamespace(text="Hello there")]), None)
        speech.jobs = Queue()
        speech.jobs.put((np.ones(16000, dtype=np.float32), speech.generation,
                         time.monotonic() - 1, 0.8, "test"))
        speech.jobs.put(None)
        with patch("faster_whisper.vad.get_speech_timestamps", return_value=[
            {"start": 0, "end": 16000},
        ]):
            speech._transcribe()
        kind, payload = speech.emit.call_args.args
        self.assertEqual(kind, "transcription_test")
        self.assertEqual(payload["text"], "Hello there")
        self.assertGreaterEqual(payload["queue_ms"], 1000)
        self.assertGreaterEqual(payload["after_capture_ms"], payload["queue_ms"])
        self.assertEqual(speech.model.transcribe.call_args.kwargs["beam_size"], 1)

    def test_relative_level_is_invariant_to_microphone_gain(self):
        for gain in (0.0002, 0.002, 0.02):
            level = RelativeSpeechLevel()
            noise = np.full(2000, gain, dtype=np.float32)
            for _ in range(40):
                level.classify(noise, active=False)
            self.assertTrue(level.classify(noise * 4, active=True))
            self.assertFalse(level.classify(noise, active=True))

    def test_noise_adapts_when_idle_and_is_frozen_during_speech(self):
        level = RelativeSpeechLevel()
        for _ in range(40):
            level.classify(np.full(2000, 0.001), active=False)
        for _ in range(40):
            level.classify(np.full(2000, 0.01), active=False)
        noise_db = level.noise_db
        self.assertAlmostEqual(noise_db, -40, places=3)
        for _ in range(40):
            self.assertTrue(level.classify(np.full(2000, 0.04), active=True))
        self.assertEqual(level.noise_db, noise_db)

    def test_hysteresis_keeps_soft_speech_until_release_margin(self):
        level = RelativeSpeechLevel()
        level.classify(np.full(2000, 0.01), active=False)
        self.assertFalse(level.classify(np.full(2000, 0.02), active=True))
        self.assertTrue(level.classify(np.full(2000, 0.04), active=True))
        self.assertTrue(level.classify(np.full(2000, 0.02), active=True))
        self.assertFalse(level.classify(np.full(2000, 0.012), active=True))

    def make_speech(self):
        speech = WakeWhisper.__new__(WakeWhisper)
        speech.detector = Mock()
        speech.detector.is_ready.return_value = False
        speech.detector.timestamps.return_value = []
        speech.keywords = "test keywords"
        speech.stream = Mock()
        speech.generation = 0
        speech.test_mode = False
        speech.level_margins = (8, 4)
        speech.jobs, speech.results = Queue(1), Queue()
        speech.emit = Mock()
        speech.reset()
        return speech

    def test_idle_audio_never_schedules_whisper(self):
        speech = self.make_speech()
        for _ in range(20):
            self.assertEqual(speech.feed(bytes(4000)), [])
        self.assertTrue(speech.jobs.empty())

    def test_test_mode_captures_without_wake_and_does_not_dispatch_stop(self):
        speech = self.make_speech()
        speech.test_mode = True
        for _ in range(10):
            speech.feed(np.full(2000, 30, dtype="<i2").tobytes())
        for _ in range(10):
            speech.feed(np.full(2000, 4000, dtype="<i2").tobytes())
        for _ in range(20):
            self.assertEqual(speech.feed(np.full(2000, 30, dtype="<i2").tobytes()), [])
        self.assertFalse(speech.jobs.empty())
        speech.detector.is_ready.side_effect = [True, False]
        speech.detector.get_result.return_value = "stop"
        self.assertEqual(speech.feed(bytes(4000)), [])
        speech.emit.assert_called_with("keyword_detected", {"phrase": "stop robot / cancel workflow"})

    def test_wake_capture_ends_on_silence(self):
        speech = self.make_speech()
        speech.detector.is_ready.side_effect = [True, False]
        speech.detector.get_result.return_value = "wake"
        speech.feed(np.full(2000, 5000, dtype="<i2").tobytes())
        speech.detector.is_ready.side_effect = None
        speech.detector.is_ready.return_value = False
        for _ in range(20):
            speech.feed(bytes(4000))
        audio, generation, *_ = speech.jobs.get_nowait()
        self.assertGreater(len(audio), 16000)
        self.assertEqual(generation, speech.generation)
        self.assertIsNone(speech.capture)

    def test_stop_invalidates_transcription_and_reset_discards_results(self):
        speech = self.make_speech()
        old_generation = speech.generation
        speech.detector.is_ready.side_effect = [True]
        speech.detector.get_result.return_value = "stop"
        self.assertEqual(speech.feed(bytes(4000)), ["Hey Glasses, stop robot"])
        self.assertGreater(speech.generation, old_generation)
        speech.results.put((old_generation, "Hey Glasses, move forward"))
        speech.detector.is_ready.side_effect = None
        speech.detector.is_ready.return_value = False
        self.assertEqual(speech.feed(bytes(4000)), [])
