"""Realtime Vietnamese TTS -> PCM 24kHz -> Opus streaming service.

Pipeline:
    Text -> Edge TTS (MP3 chunks) -> ffmpeg stdin/stdout (PCM int16 24kHz mono) -> OpusEncoder (60ms frames)
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from typing import AsyncGenerator

import edge_tts

from app.audio.opus_codec import OpusEncoder
from app.config import get_settings

logger = logging.getLogger(__name__)


class TTSService:
    """Streams TTS audio as Opus frames in realtime for ESP32-C3 playback."""

    def __init__(self) -> None:
        settings = get_settings()
        self.voice = settings.tts_voice
        self.rate = settings.tts_rate
        self.sample_rate = settings.audio_output_sample_rate
        self.channels = settings.audio_output_channels
        self.frame_duration_ms = settings.audio_output_frame_duration_ms

    @property
    def frame_duration_s(self) -> float:
        return self.frame_duration_ms / 1000.0

    async def synthesize_opus_stream(
        self,
        text: str,
        *,
        voice: str | None = None,
        rate: str | None = None,
    ) -> AsyncGenerator[bytes, None]:
        """Stream Vietnamese speech as 60ms Opus binary frames."""
        cleaned = (text or "").strip()
        if not cleaned:
            return

        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg is required for MP3 -> PCM 24kHz conversion but was not found in PATH")

        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel", "error",
            "-f", "mp3",
            "-i", "pipe:0",
            "-f", "s16le",
            "-ac", str(self.channels),
            "-ar", str(self.sample_rate),
            "pipe:1",
        ]

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert process.stdin is not None
        assert process.stdout is not None

        encoder = OpusEncoder()
        frame_bytes = encoder.frame_bytes

        async def _feed_edge_tts() -> None:
            try:
                communicate = edge_tts.Communicate(
                    cleaned,
                    voice=voice or self.voice,
                    rate=rate or self.rate,
                )
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        process.stdin.write(chunk["data"])
                        await process.stdin.drain()
            except Exception as exc:
                logger.error("Edge TTS streaming error: %s", exc)
                raise
            finally:
                try:
                    process.stdin.close()
                except Exception:
                    pass

        feeder = asyncio.create_task(_feed_edge_tts())
        pcm_buffer = bytearray()
        frame_count = 0

        try:
            while True:
                pcm_chunk = await process.stdout.read(frame_bytes * 2)
                if not pcm_chunk:
                    break
                pcm_buffer.extend(pcm_chunk)
                while len(pcm_buffer) >= frame_bytes:
                    frame = bytes(pcm_buffer[:frame_bytes])
                    del pcm_buffer[:frame_bytes]
                    frame_count += 1
                    yield encoder.encode(frame)

            # Flush remaining partial frame with zero-padding
            if pcm_buffer:
                pcm_buffer.extend(b"\x00" * (frame_bytes - len(pcm_buffer)))
                frame_count += 1
                yield encoder.encode(bytes(pcm_buffer))

            await feeder
            await process.wait()
            if process.returncode != 0:
                err_bytes = await process.stderr.read() if process.stderr else b""
                logger.warning(
                    "ffmpeg exited with code %s: %s",
                    process.returncode,
                    err_bytes.decode("utf-8", errors="ignore").strip(),
                )
            logger.info("TTS synthesized %d Opus frames for text: %s", frame_count, cleaned[:80])
        except asyncio.CancelledError:
            feeder.cancel()
            if process.returncode is None:
                process.kill()
            raise
        finally:
            if not feeder.done():
                feeder.cancel()
            if process.returncode is None:
                process.kill()
