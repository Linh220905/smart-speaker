"""Speaker management, manual test announcement, and transaction history endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app import db
from app.audio.chunk_synthesizer import amount_to_tokens, tokens_to_text
from app.models import (
    AnnounceRequest,
    AnnounceResponse,
    DeviceInfo,
    TransactionRecord,
)
from app.websocket.manager import speaker_manager

router = APIRouter(prefix="/api/v1", tags=["Speaker & Transactions"])


@router.get("/speaker/devices", response_model=list[DeviceInfo])
async def list_connected_devices() -> list[DeviceInfo]:
    """Liệt kê tất cả loa ESP32-C3 đang kết nối WebSocket."""
    return speaker_manager.list_devices()


@router.post("/speaker/announce", response_model=AnnounceResponse)
async def announce_to_speaker(body: AnnounceRequest) -> AnnounceResponse:
    """Phát thử thông báo hoặc giả lập thông báo giao dịch xuống loa ESP32-C3."""
    if body.text:
        text = body.text.strip()
        queued = await speaker_manager.enqueue_announcement(
            text,
            amount=None,
            device_id=body.device_id,
            play_chime=body.play_chime,
        )
    elif body.amount is not None:
        text = tokens_to_text(amount_to_tokens(body.amount))
        queued = await speaker_manager.enqueue_announcement(
            text,
            amount=body.amount,
            device_id=body.device_id,
            play_chime=body.play_chime,
        )
    else:
        raise HTTPException(
            status_code=400,
            detail="Cần truyền 'text' hoặc 'amount' để phát thông báo ra loa.",
        )

    return AnnounceResponse(
        success=bool(queued),
        announcement_text=text,
        queued_devices=queued,
    )


@router.get("/transactions", response_model=list[TransactionRecord])
async def get_transactions(limit: int = Query(default=50, ge=1, le=200)) -> list[TransactionRecord]:
    """Lấy danh sách các giao dịch đã nhận qua webhook."""
    rows = db.list_transactions(limit=limit)
    return [TransactionRecord(**row) for row in rows]
