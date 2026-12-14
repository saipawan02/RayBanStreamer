"""Mux glasses media with its original timestamps before FFmpeg transcoding."""

from __future__ import annotations

import io
import logging
import subprocess
from fractions import Fraction
from pathlib import Path

LOG = logging.getLogger(__name__)
MICROSECOND = Fraction(1, 1_000_000)
MAX_PENDING_BYTES = 16_000_000
PRE_VIDEO_AUDIO_US = 2_000_000
AUDIO_JITTER_US = 20_000


class TimestampedPublisher:
    """Accept the existing WebSocket packets and publish synchronized A/V."""

    def __init__(
        self, session_id: str, sample_rate: int, output_url: str, stderr_path: Path,
        *, ffmpeg: str = "ffmpeg", video_only: bool = False,
    ) -> None:
        self.session_id = session_id
        self.video_only = video_only
        self.sample_rate = sample_rate
        self.output_url = output_url
        self.stderr_path = stderr_path
        self.ffmpeg = ffmpeg
        self.pending: list[tuple[int, int, bytes]] = []
        self.pending_bytes = 0
        self.first_pts: dict[int, int] = {}
        self.video_probe = bytearray()
        self.dimensions: tuple[int, int] | None = None
        self.origin_us: int | None = None
        self.last_pts: dict[int, int] = {}
        self.audio_next_pts_us: int | None = None
        self.audio_samples = 0
        self.audio_timestamp_jitter = 0
        self.process: subprocess.Popen | None = None
        self.container = None
        self.stderr_file = None

    def push(self, stream_type: int, pts_us: int, payload: bytes) -> bool:
        """Return True when this packet starts FFmpeg. Call serially per session."""
        if stream_type not in (1, 2) or pts_us < 0 or not payload:
            raise ValueError("Invalid media packet")
        if self.video_only and stream_type != 1:
            raise ValueError("Audio is disabled for this video-only session")
        if stream_type == 2:
            if len(payload) % 2:
                raise ValueError("PCM audio payload must contain whole 16-bit samples")
            expected_us = self.audio_next_pts_us if self.audio_next_pts_us is not None else pts_us
            difference_us = pts_us - expected_us
            if abs(difference_us) > AUDIO_JITTER_US:
                self.audio_timestamp_jitter += 1
                if self.audio_timestamp_jitter <= 3 or self.audio_timestamp_jitter % 100 == 0:
                    LOG.warning(
                        "Session %s audio source PTS differs from next PCM sample by %.1f ms",
                        self.session_id[:8], difference_us / 1000,
                    )
            pts_us = max(expected_us, pts_us - AUDIO_JITTER_US)
            samples = len(payload) // 2
            self.audio_samples += samples
            self.audio_next_pts_us = pts_us + samples * 1_000_000 // self.sample_rate
        previous = self.last_pts.get(stream_type)
        if previous is not None and pts_us < previous:
            raise ValueError(
                f"Nonmonotonic stream {stream_type} timestamp: {pts_us} < {previous}"
            )
        self.last_pts[stream_type] = pts_us
        self.first_pts.setdefault(stream_type, pts_us)
        if self.container is not None:
            self._mux(stream_type, pts_us, payload)
            return False

        self.pending.append((stream_type, pts_us, payload))
        self.pending_bytes += len(payload)
        if stream_type == 2 and 1 not in self.first_pts:
            while self.pending and pts_us - self.pending[0][1] > PRE_VIDEO_AUDIO_US:
                _, _, old_payload = self.pending.pop(0)
                self.pending_bytes -= len(old_payload)
            self.first_pts[2] = self.pending[0][1]
        if stream_type == 1 and self.dimensions is None:
            self.video_probe.extend(payload)
            self.dimensions = self._video_dimensions()
        if self.pending_bytes > MAX_PENDING_BYTES:
            raise RuntimeError("Media startup buffer filled before both tracks were ready")
        if (not self.video_only and len(self.first_pts) < 2) or self.dimensions is None:
            return False

        self.origin_us = min(self.first_pts.values())
        if self.video_only:
            LOG.info("Session %s video-only source PTS: %d", self.session_id[:8], self.first_pts[1])
        else:
            LOG.info(
                "Session %s source PTS: video=%d audio=%d offset_ms=%.1f",
                self.session_id[:8], self.first_pts[1], self.first_pts[2],
                (self.first_pts[2] - self.first_pts[1]) / 1000,
            )
        self._start()
        try:
            for kind, timestamp, data in sorted(self.pending, key=lambda item: item[1]):
                self._mux(kind, timestamp, data)
        finally:
            self.pending.clear()
            self.pending_bytes = 0
            self.video_probe.clear()
        return True

    def _video_dimensions(self) -> tuple[int, int] | None:
        """Read the HEVC SPS from the first buffered packets."""
        import av

        try:
            with av.open(io.BytesIO(self.video_probe), format="hevc") as source:
                video = source.streams.video[0]
                width, height = video.codec_context.width, video.codec_context.height
                if width > 0 and height > 0:
                    return width, height
        except (av.FFmpegError, IndexError, ValueError):
            pass
        return None

    def _start(self) -> None:
        import av

        assert self.dimensions is not None
        self.stderr_file = self.stderr_path.open("w")
        command = [
            self.ffmpeg, "-hide_banner", "-loglevel", "warning",
            "-f", "matroska", "-i", "pipe:0",
            "-map", "0:v:0",
            "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
            "-pix_fmt", "yuv420p", "-fps_mode", "passthrough",
            "-force_key_frames", "expr:gte(t,n_forced*1)", "-sc_threshold", "0",
        ]
        if not self.video_only:
            command += ["-map", "0:a:0", "-af", "aresample=async=1000:first_pts=0",
                        "-c:a", "aac", "-b:a", "128k"]
        command += ["-flush_packets", "1", "-f", "flv", self.output_url]
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=self.stderr_file, bufsize=0,
        )
        assert self.process.stdin is not None
        try:
            self.container = av.open(
                self.process.stdin, mode="w", format="matroska",
                options={"live": "1", "cluster_time_limit": "100"},
            )
            self.video_stream = self.container.add_stream("hevc", rate=24)
            self.video_stream.width, self.video_stream.height = self.dimensions
            self.video_stream.time_base = MICROSECOND
            if not self.video_only:
                self.audio_stream = self.container.add_stream("pcm_s16le", rate=self.sample_rate)
                self.audio_stream.layout = "mono"
                self.audio_stream.time_base = MICROSECOND
        except Exception:
            self.close()
            raise

    def _mux(self, stream_type: int, pts_us: int, payload: bytes) -> None:
        import av

        assert self.container is not None and self.origin_us is not None
        if self.process is None or self.process.poll() is not None:
            raise RuntimeError("FFmpeg media publisher stopped")
        packet = av.Packet(payload)
        packet.stream = self.video_stream if stream_type == 1 else self.audio_stream
        packet.time_base = MICROSECOND
        packet.pts = pts_us - self.origin_us
        packet.dts = packet.pts
        self.container.mux(packet)

    def close(self) -> None:
        if self.container is not None:
            try:
                self.container.close()
            except (OSError, RuntimeError):
                LOG.exception("Could not close timestamped media container")
            self.container = None
        if self.process is not None:
            if self.process.stdin is not None and not self.process.stdin.closed:
                self.process.stdin.close()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        if self.stderr_file is not None:
            self.stderr_file.close()
