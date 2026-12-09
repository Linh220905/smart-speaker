"""Opus encoder and payment chime generator for Xiaozhi ESP32-C3.

Audio format (matches Xiaozhi ESP32-C3 firmware):
- Server -> ESP32-C3: Opus 24kHz, mono, 60ms/frame (1440 samples = 2880 bytes PCM int16).
"""

from __future__ import annotations

import logging
import math
import struct
from functools import lru_cache

import opuslib

from app.config import get_settings

logger = logging.getLogger(__name__)


class OpusEncoder:
    """Encode PCM int16 mono -> Opus packets for ESP32-C3."""

    def __init__(
        self,
        sample_rate: int | None = None,
        channels: int | None = None,
        frame_duration_ms: int | None = None,
        bitrate: int | None = None,
    ) -> None:
        settings = get_settings()
        self.sample_rate = sample_rate or settings.audio_output_sample_rate
        self.channels = channels or settings.audio_output_channels
        self.frame_duration_ms = frame_duration_ms or settings.audio_output_frame_duration_ms
        self.frame_size = self.sample_rate * self.frame_duration_ms // 1000
        self.frame_bytes = self.frame_size * 2 * self.channels  # int16 = 2 bytes

        self._encoder = opuslib.Encoder(
            fs=self.sample_rate,
            channels=self.channels,
            application=opuslib.APPLICATION_AUDIO,
        )
        self._encoder.bitrate = max(16000, int(bitrate or settings.audio_output_opus_bitrate))

    def encode(self, pcm_frame: bytes) -> bytes:
        """Encode exactly one PCM int16 frame into an Opus packet."""
        if len(pcm_frame) < self.frame_bytes:
            pcm_frame = pcm_frame + b"\x00" * (self.frame_bytes - len(pcm_frame))
        return self._encoder.encode(pcm_frame, self.frame_size)

    def encode_pcm_stream(self, pcm_data: bytes) -> list[bytes]:
        """Split raw PCM int16 bytes into 60ms frames and encode all to Opus."""
        frames: list[bytes] = []
        offset = 0
        total = len(pcm_data)
        while offset < total:
            chunk = pcm_data[offset : offset + self.frame_bytes]
            if len(chunk) < self.frame_bytes:
                chunk = chunk + b"\x00" * (self.frame_bytes - len(chunk))
            frames.append(self._encoder.encode(chunk, self.frame_size))
            offset += self.frame_bytes
        return frames


def _synthesize_tone_pcm(
    freq_hz: float,
    duration_s: float,
    sample_rate: int,
    amplitude: float = 0.35,
) -> bytes:
    """Synthesize a soft exponentially decaying sine chime in PCM int16."""
    num_samples = int(sample_rate * duration_s)
    samples: list[int] = []
    attack = max(1, int(sample_rate * 0.008))
    for i in range(num_samples):
        t = i / sample_rate
        env = min(1.0, i / attack) * math.exp(-6.5 * t)
        val = (
            math.sin(2.0 * math.pi * freq_hz * t)
            + 0.25 * math.sin(2.0 * math.pi * (freq_hz * 2.0) * t)
        )
        sample = max(-32767, min(32767, int(val * amplitude * env * 32767)))
        samples.append(sample)
    return struct.pack(f"<{len(samples)}h", *samples)


@lru_cache(maxsize=1)
def get_payment_chime_opus_frames() -> tuple[bytes, ...]:
    """Generate and cache a pleasant two-tone 'ting-ting' notification chime as Opus frames."""
    settings = get_settings()
    sr = settings.audio_output_sample_rate

    # Two-note ascending chime: E6 (1318.5 Hz) -> A6 (1760.0 Hz) + short pause
    tone1 = _synthesize_tone_pcm(1318.5, 0.14, sr, amplitude=0.32)
    tone2 = _synthesize_tone_pcm(1760.0, 0.24, sr, amplitude=0.35)
    silence = b"\x00" * (int(sr * 0.08) * 2)

    encoder = OpusEncoder()
    frames = encoder.encode_pcm_stream(tone1 + tone2 + silence)
    logger.info("Pre-generated payment chime: %d Opus frames", len(frames))
    return tuple(frames)
