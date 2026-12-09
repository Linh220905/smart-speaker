"""Xiaozhi-compatible WebSocket handler and realtime Opus audio streamer for ESP32-C3.

Protocol (matches XIaozhi/custom_server_xiaozhi):
- Client connects with headers: device-id, client-id, protocol-version (or ?device_id=...)
- Client -> Server: {"type": "hello", ...}
- Server -> Client: {"type": "hello", "transport": "websocket", "session_id": "...", "audio_params": {...}}
- Proactive Payment Announcement (Server -> Client):
    1. JSON: {"type": "tts", "state": "start", "session_id": "..."}
    2. JSON: {"type": "tts", "state": "sentence_start", "text": "...", "session_id": "..."}
    3. Binary: 60ms Opus frames (24kHz mono) streamed in realtime with pacing
    4. JSON: {"type": "tts", "state": "stop", "session_id": "..."}
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from fastapi import WebSocket, WebSocketDisconnect

from app import db
from app.audio.chunk_synthesizer import get_chunk_synthesizer
from app.audio.opus_codec import get_payment_chime_opus_frames
from app.audio.tts_service import TTSService
from app.config import get_settings
from app.models import AudioParams, DeviceInfo, ServerHello

logger = logging.getLogger(__name__)


@dataclass
class AnnouncementJob:
    text: str
    amount: Optional[int] = None
    play_chime: bool = True


@dataclass
class DeviceConnection:
    device_id: str
    client_id: str
    session_id: str
    protocol_version: int
    websocket: WebSocket
    connected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    is_speaking: bool = False
    aborted: bool = False
    queue: asyncio.Queue[AnnouncementJob] = field(default_factory=asyncio.Queue)
    worker_task: Optional[asyncio.Task] = None


class SpeakerWebSocketManager:
    """Manages active ESP32-C3 WebSocket connections and realtime TTS streaming."""

    def __init__(self, tts_service: TTSService | None = None) -> None:
        self._connections: dict[str, DeviceConnection] = {}
        self._tts = tts_service or TTSService()

    @property
    def tts_service(self) -> TTSService:
        return self._tts

    def list_devices(self) -> list[DeviceInfo]:
        return [
            DeviceInfo(
                device_id=conn.device_id,
                client_id=conn.client_id,
                session_id=conn.session_id,
                protocol_version=conn.protocol_version,
                is_speaking=conn.is_speaking,
                queue_size=conn.queue.qsize(),
                connected_at=conn.connected_at,
            )
            for conn in self._connections.values()
        ]

    def get_device_ids(self) -> list[str]:
        return list(self._connections.keys())

    async def handle_client(self, ws: WebSocket) -> None:
        """Main lifecycle handler for a single ESP32-C3 WebSocket connection."""
        await ws.accept()

        raw_device_id = (
            ws.headers.get("device-id")
            or ws.query_params.get("device_id")
            or f"esp32-{uuid.uuid4().hex[:8]}"
        ).strip()
        client_id = (
            ws.headers.get("client-id")
            or ws.query_params.get("client_id")
            or "esp32c3"
        ).strip()
        try:
            proto_version = int(ws.headers.get("protocol-version", "1"))
        except ValueError:
            proto_version = 1

        session_id = str(uuid.uuid4())
        conn = DeviceConnection(
            device_id=raw_device_id,
            client_id=client_id,
            session_id=session_id,
            protocol_version=proto_version,
            websocket=ws,
        )

        # Replace any stale connection with the same device_id
        previous = self._connections.get(raw_device_id)
        if previous and previous.worker_task and not previous.worker_task.done():
            previous.worker_task.cancel()

        self._connections[raw_device_id] = conn
        db.upsert_speaker(raw_device_id)
        conn.worker_task = asyncio.create_task(self._playback_worker(conn))
        keepalive_task = asyncio.create_task(self._keepalive_loop(conn))
        logger.info("[%s] ESP32-C3 connected (session=%s, proto=v%d)", raw_device_id, session_id[:8], proto_version)

        try:
            while True:
                raw = await ws.receive()
                if raw["type"] == "websocket.receive":
                    if raw.get("text"):
                        await self._on_text(conn, raw["text"])
                    # Binary frames from ESP32 mic are ignored in notification-speaker mode
                elif raw["type"] == "websocket.disconnect":
                    break
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.error("[%s] WebSocket error: %s", raw_device_id, exc)
        finally:
            keepalive_task.cancel()
            if conn.worker_task and not conn.worker_task.done():
                conn.worker_task.cancel()
            if self._connections.get(raw_device_id) is conn:
                self._connections.pop(raw_device_id, None)
            logger.info("[%s] ESP32-C3 disconnected", raw_device_id)

    async def _keepalive_loop(self, conn: DeviceConnection, interval_s: float = 30.0) -> None:
        """Send periodic JSON heartbeat so NAT/WiFi routers do not drop idle ESP32-C3 sockets."""
        try:
            while True:
                await asyncio.sleep(interval_s)
                if not conn.is_speaking:
                    await conn.websocket.send_text(
                        json.dumps({"type": "ping", "session_id": conn.session_id})
                    )
        except (asyncio.CancelledError, Exception):
            return

    async def _on_text(self, conn: DeviceConnection, raw_text: str) -> None:
        try:
            msg = json.loads(raw_text)
        except json.JSONDecodeError:
            logger.warning("[%s] Invalid JSON: %s", conn.device_id, raw_text[:100])
            return

        msg_type = msg.get("type", "")
        logger.info("[%s] <- %s", conn.device_id, msg_type)

        if msg_type == "hello":
            settings = get_settings()
            hello = ServerHello(
                session_id=conn.session_id,
                audio_params=AudioParams(
                    format="opus",
                    sample_rate=settings.audio_output_sample_rate,
                    channels=settings.audio_output_channels,
                    frame_duration=settings.audio_output_frame_duration_ms,
                ),
            )
            await conn.websocket.send_text(hello.model_dump_json())
            logger.info("[%s] -> hello (session=%s)", conn.device_id, conn.session_id[:8])

        elif msg_type == "abort":
            conn.aborted = True
            logger.info("[%s] Playback aborted by device", conn.device_id)

        elif msg_type == "ping":
            await conn.websocket.send_text(
                json.dumps({"type": "pong", "session_id": conn.session_id})
            )

        elif msg_type == "announce_wifi":
            ssid = str(msg.get("ssid", "")).strip()
            text = f"Đã kết nối wifi {ssid}." if ssid else "Đã kết nối wifi thành công."
            await self.enqueue_announcement(text, device_id=conn.device_id, play_chime=True)

    async def enqueue_announcement(
        self,
        text: str,
        *,
        amount: Optional[int] = None,
        device_id: Optional[str] = None,
        play_chime: Optional[bool] = None,
    ) -> list[str]:
        """Queue an announcement for a specific ESP32-C3 or broadcast to all connected devices.

        When `amount` is provided and pre-recorded Vietnamese chunks are loaded,
        uses zero-delay in-memory chunk concatenation instead of live TTS.
        """
        settings = get_settings()
        use_chime = settings.play_payment_chime if play_chime is None else play_chime

        targets: list[DeviceConnection] = []
        if device_id:
            conn = self._connections.get(device_id)
            if conn:
                targets.append(conn)
            else:
                logger.warning("Target device '%s' not connected; active=%s", device_id, list(self._connections.keys()))
        else:
            targets = list(self._connections.values())

        queued_ids: list[str] = []
        for conn in targets:
            await conn.queue.put(AnnouncementJob(text=text, amount=amount, play_chime=use_chime))
            queued_ids.append(conn.device_id)

        return queued_ids

    async def _playback_worker(self, conn: DeviceConnection) -> None:
        """Sequentially stream queued announcements to a single ESP32-C3."""
        try:
            while True:
                job = await conn.queue.get()
                try:
                    await self._stream_announcement(conn, job)
                except Exception as exc:
                    logger.error("[%s] Failed streaming announcement: %s", conn.device_id, exc)
                finally:
                    conn.queue.task_done()
        except asyncio.CancelledError:
            return

    async def _stream_announcement(self, conn: DeviceConnection, job: AnnouncementJob) -> None:
        """Stream one announcement using the Xiaozhi TTS start -> Opus frames -> stop protocol."""
        ws = conn.websocket
        conn.is_speaking = True
        conn.aborted = False

        frame_interval = self._tts.frame_duration_s  # 0.060s for 60ms Opus frame
        prefill_frames = 3  # Small burst to fill ESP32-C3 jitter buffer smoothly

        try:
            await ws.send_text(
                json.dumps(
                    {"type": "tts", "state": "start", "session_id": conn.session_id},
                    ensure_ascii=False,
                )
            )
            await ws.send_text(
                json.dumps(
                    {
                        "type": "tts",
                        "state": "sentence_start",
                        "text": job.text,
                        "session_id": conn.session_id,
                    },
                    ensure_ascii=False,
                )
            )

            sent_count = 0
            stream_start = time.monotonic()

            async def _send_paced(opus_frame: bytes) -> None:
                nonlocal sent_count, stream_start
                await ws.send_bytes(opus_frame)
                sent_count += 1
                if sent_count > prefill_frames:
                    target_time = stream_start + (sent_count - prefill_frames) * frame_interval
                    delay = target_time - time.monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)

            # 1. Optional payment notification chime ("ting-ting")
            if job.play_chime:
                for chime_frame in get_payment_chime_opus_frames():
                    if conn.aborted:
                        break
                    await _send_paced(chime_frame)

            # 2. Zero-delay chunk concatenation for payment amounts, or live TTS fallback
            if not conn.aborted:
                chunk_synth = get_chunk_synthesizer()
                if job.amount is not None and chunk_synth.is_ready:
                    opus_frames, _ = chunk_synth.synthesize_amount_opus(job.amount, include_chime=False)
                    for opus_frame in opus_frames:
                        if conn.aborted:
                            break
                        await _send_paced(opus_frame)
                else:
                    async for opus_frame in self._tts.synthesize_opus_stream(job.text):
                        if conn.aborted:
                            break
                        await _send_paced(opus_frame)

            await ws.send_text(
                json.dumps(
                    {"type": "tts", "state": "stop", "session_id": conn.session_id},
                    ensure_ascii=False,
                )
            )
            logger.info(
                "[%s] Streamed announcement (%d Opus frames): %s",
                conn.device_id,
                sent_count,
                job.text[:80],
            )
        finally:
            conn.is_speaking = False


# Global singleton manager shared across FastAPI routers
speaker_manager = SpeakerWebSocketManager()
