"""Local keyword spotting followed by bounded Whisper command transcription."""

from collections import deque
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Thread
import math
import time
from uuid import uuid4

import numpy as np

ROOT = Path(__file__).resolve().parent
KWS_ROOT = ROOT / "models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"


def command_tail(blocks, token_times, stream_samples):
    """Trim before the last wake token, retaining a short boundary safety margin."""
    audio = np.concatenate(list(blocks))
    buffered_start = stream_samples - len(audio)
    if token_times:
        # Token emissions are approximate boundaries, not word-end alignments.
        cut = int((token_times[-1] + 0.08) * 16000) - buffered_start
        cut = min(len(audio), max(0, cut))
    else:
        cut = max(0, len(audio) - 4000)  # 250 ms fallback for older detectors
    return audio[cut:]


class RelativeSpeechLevel:
    """Estimate background from idle audio; freeze it during each command."""

    def __init__(self, margin_db: float = 8.0, release_db: float = 4.0):
        if not (math.isfinite(margin_db) and math.isfinite(release_db)
                and 0 < release_db < margin_db):
            raise ValueError("Speech margins must satisfy 0 < release dB < start dB")
        self.margin_db, self.release_db = margin_db, release_db
        self.history = deque()
        self.noise_db = -80.0
        self.speaking = False

    def classify(self, samples, *, active: bool) -> bool:
        if not len(samples):
            return False
        level_db = 20 * math.log10(max(float(np.sqrt(np.mean(samples**2))), 1e-5))
        if not active:
            self.history.append((level_db, len(samples)))
            while sum(length for _, length in self.history) > 80000 and len(self.history) > 1:
                self.history.popleft()
            # Lower-energy frames resist brief speech and transient noises during idle.
            self.noise_db = float(np.percentile([level for level, _ in self.history], 20))
            self.speaking = False
            return False
        delta = level_db - self.noise_db
        threshold = self.release_db if self.speaking else self.margin_db
        self.speaking = delta >= threshold
        return self.speaking


class WakeWhisper:
    """Keep capture responsive while a single worker transcribes activated audio."""

    def __init__(self, settings: dict[str, str], emit, *, transcriber=None):
        import sentencepiece as spm
        import sherpa_onnx

        self.emit = emit
        self.test_mode = settings.get("TRANSCRIPTION_TEST", "0") == "1"
        root = Path(settings.get("WAKE_MODEL_DIR", str(KWS_ROOT)))
        tokenizer = spm.SentencePieceProcessor(model_file=str(root / "bpe.model"))
        keywords = "/".join(
            " ".join(tokenizer.encode(phrase.upper(), out_type=str)) + f" @{label}"
            for phrase, label in (("hey glasses", "wake"), ("stop robot", "stop"),
                                  ("cancel workflow", "stop"))
        )
        self.detector = sherpa_onnx.KeywordSpotter(
            tokens=str(root / "tokens.txt"),
            encoder=str(next(root.glob("encoder*.int8.onnx"))),
            decoder=str(next(root.glob("decoder*.int8.onnx"))),
            joiner=str(next(root.glob("joiner*.int8.onnx"))),
            keywords_file=str(root / "keywords.txt"), num_threads=2,
        )
        self.keywords = keywords
        self.stream = self.detector.create_stream(keywords)
        if transcriber is None:
            from faster_whisper import WhisperModel
            self.model_name = settings.get("WHISPER_MODEL", "base.en")
            self.model = WhisperModel(
                self.model_name, device=settings.get("WHISPER_DEVICE", "cpu"),
                compute_type=settings.get("WHISPER_COMPUTE_TYPE", "int8"),
                download_root=str(ROOT / "models/whisper"), local_files_only=True,
            )
        else:
            self.model_name = getattr(transcriber, "model", "MiniCPM-o-4_5")
            self.model = transcriber
        self.beam_size = int(settings.get("WHISPER_BEAM_SIZE", "1"))
        if not 1 <= self.beam_size <= 10:
            raise ValueError("WHISPER_BEAM_SIZE must be between 1 and 10")
        self.level_margins = (
            float(settings.get("SPEECH_START_DELTA_DB", "8")),
            float(settings.get("SPEECH_RELEASE_DELTA_DB", "4")),
        )
        self.jobs = Queue(maxsize=1)
        self.results = Queue()
        self.generation = 0
        self.reset()
        self.worker = Thread(target=self._transcribe, daemon=True, name="whisper-stt")
        self.worker.start()

    def reset(self):
        self.generation += 1
        self.pre_roll = deque(maxlen=12)  # 1.5 seconds at the capture block size
        self.capture = None
        self.samples = 0
        self.silence = 0
        self.detector_samples = 0
        self.status_samples = 0
        self.status_peak = 0.0
        self.level = RelativeSpeechLevel(*self.level_margins)
        self.stream = self.detector.create_stream(self.keywords)

    def feed(self, pcm: bytes) -> list[str]:
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        if not len(samples):
            return []
        self.pre_roll.append(samples)
        self.detector_samples += len(samples)
        capture_includes_block = False
        self.stream.accept_waveform(16000, samples)
        while self.detector.is_ready(self.stream):
            self.detector.decode_stream(self.stream)
            keyword = self.detector.get_result(self.stream)
            if keyword:
                token_times = self.detector.timestamps(self.stream)
                stream_samples = self.detector_samples
                self.stream = self.detector.create_stream(self.keywords)
                self.detector_samples = 0
                if keyword == "stop":
                    if self.test_mode:
                        self.emit("keyword_detected", {"phrase": "stop robot / cancel workflow"})
                        continue
                    self.generation += 1
                    self.capture = None
                    return ["Hey Glasses, stop robot"]
                if keyword == "wake":
                    if self.test_mode:
                        # Full-transcription test mode intentionally keeps all speech.
                        self.emit("wake_detected", {"phrase": "hey glasses"})
                        break
                    tail = command_tail(self.pre_roll, token_times, stream_samples)
                    self.capture = [tail]
                    capture_includes_block = True
                    self.samples = sum(len(block) for block in self.capture)
                    self.silence = 0
                    self.emit("wake_detected", {"phrase": "hey glasses"})
                break
        testing = getattr(self, "test_mode", False)
        if testing and self.capture is None and len(self.level.history) >= 8:
            if self.level.classify(samples, active=True):
                self.capture = list(self.pre_roll)[:-1]
                self.samples = sum(len(block) for block in self.capture)
                self.silence = 0
        speaking = self.level.classify(samples, active=self.capture is not None)
        self.status_samples = getattr(self, "status_samples", 0) + len(samples)
        self.status_peak = max(getattr(self, "status_peak", 0.0), float(np.max(np.abs(samples))))
        if self.status_samples >= 160000:
            self.emit("audio_status", {
                "audio": "receiving",
                "state": "capturing_command" if self.capture is not None else "waiting_for_wake",
                "wake_phrase": "hey glasses",
                "peak_dbfs": round(20 * math.log10(max(self.status_peak, 1e-5)), 1),
                "noise_dbfs": round(self.level.noise_db, 1),
            })
            self.status_samples = 0
            self.status_peak = 0.0
        if self.capture is not None:
            if not capture_includes_block:
                self.capture.append(samples)
                self.samples += len(samples)
            self.silence = 0 if speaking else self.silence + len(samples)
            if (self.silence >= 12800 and self.samples >= 32000) or self.samples >= 240000:
                try:
                    self.jobs.put_nowait((
                        np.concatenate(self.capture), self.generation, time.monotonic(),
                        self.silence / 16000, uuid4().hex,
                    ))
                except Full:
                    self.emit("agent_error", {"stage": "audio", "message": "Transcriber busy."})
                self.capture = None
        texts = []
        while True:
            try:
                generation, text = self.results.get_nowait()
                if generation == self.generation:
                    texts.append(text)
            except Empty:
                return texts

    def _transcribe(self):
        while True:
            job = self.jobs.get()
            if job is None:
                return
            audio, generation, queued_at, endpoint_s, utterance_id = job
            started = time.monotonic()
            timing = {"utterance_id": utterance_id, "audio_ms": round(len(audio) / 16),
                      "model": getattr(self, "model_name", "unknown"),
                      "queue_ms": round((started - queued_at) * 1000),
                      "endpoint_ms": round(endpoint_s * 1000)}
            if getattr(self, "model_name", None) != "MiniCPM-o-4_5":
                timing["beam_size"] = self.beam_size
            try:
                if generation != self.generation:
                    continue
                from faster_whisper.vad import VadOptions, collect_chunks, get_speech_timestamps
                spans = get_speech_timestamps(audio, VadOptions(
                    threshold=0.6, min_speech_duration_ms=250,
                    min_silence_duration_ms=300, speech_pad_ms=200,
                ))
                timing["vad_ms"] = round((time.monotonic() - started) * 1000)
                if not spans:
                    self.emit("transcription_timing", {**timing, "outcome": "no_speech"})
                    continue
                if getattr(self, "model_name", None) == "MiniCPM-o-4_5":
                    # Keep the utterance envelope; MiniCPM's audio encoder needs its
                    # leading/trailing context even after VAD confirms speech.
                    filtered = audio
                else:
                    chunks, _ = collect_chunks(audio, spans)
                    filtered = np.concatenate(chunks)
                timing["speech_ms"] = round(len(filtered) / 16)
                decode_started = time.monotonic()
                self.emit("transcription_started", timing)
                segments, _ = self.model.transcribe(
                    filtered, language="en", beam_size=self.beam_size, vad_filter=False,
                    temperature=0.0,
                    condition_on_previous_text=False,
                )
                text = " ".join(segment.text.strip() for segment in segments).strip()
                finished = time.monotonic()
                timing.update({
                    "inference_ms": round((finished - decode_started) * 1000),
                    "processing_ms": round((finished - started) * 1000),
                    "after_capture_ms": round((finished - queued_at) * 1000),
                    "rtf": round((finished - started) / (len(audio) / 16000), 3),
                    "outcome": "transcribed" if text else "empty",
                })
                self.emit("transcription_timing", timing)
                if text:
                    if generation != self.generation:
                        continue
                    if self.test_mode:
                        self.emit("transcription_test", {"text": text, "final": True, **timing})
                        continue
                    # Activation was verified acoustically; Whisper need not repeat the wake phrase.
                    from agent import WAKE
                    text = WAKE.sub("", text).strip()
                    if text and generation == self.generation:
                        self.results.put((generation, "Hey Glasses, " + text))
            except Exception as error:
                self.emit("agent_error", {"stage": "transcription", "error": type(error).__name__})
            finally:
                self.jobs.task_done()

    def close(self):
        self.generation += 1
        try:
            self.jobs.get_nowait()
        except Empty:
            pass
        self.jobs.put_nowait(None)
