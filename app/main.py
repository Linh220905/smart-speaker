"""FastAPI application entry point for SmartSpeaker."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware

from app import db
from app.api.payments import router as payments_router
from app.api.speaker import router as speaker_router
from app.api.webhooks import router as webhooks_router
from app.audio.chunk_synthesizer import get_chunk_synthesizer
from app.audio.opus_codec import get_payment_chime_opus_frames
from app.models import HealthResponse
from app.websocket.manager import speaker_manager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    try:
        get_payment_chime_opus_frames()
        get_chunk_synthesizer()
    except Exception as exc:
        logger.warning("Could not pre-load audio assets: %s", exc)
    logger.info("SmartSpeaker API started")
    yield
    logger.info("SmartSpeaker API shutting down")


app = FastAPI(
    title="SmartSpeaker Payment & Realtime Audio API",
    description=(
        "Backend FastAPI cho loa thông báo chuyển khoản (PayOS + VietQR) "
        "với WebSocket realtime Opus audio streaming tương thích Xiaozhi ESP32-C3."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(payments_router)
app.include_router(webhooks_router)
app.include_router(speaker_router)


@app.get("/health", response_model=HealthResponse, tags=["System"])
async def health_check() -> HealthResponse:
    devices = speaker_manager.get_device_ids()
    return HealthResponse(
        status="ok",
        connected_devices=len(devices),
        devices=devices,
    )


@app.websocket("/")
async def websocket_root(ws: WebSocket) -> None:
    """Xiaozhi ESP32-C3 default WebSocket endpoint (`WS /`)."""
    await speaker_manager.handle_client(ws)


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    """Alias WebSocket endpoint (`WS /ws`) cho ESP32-C3."""
    await speaker_manager.handle_client(ws)
