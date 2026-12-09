"""Pydantic models for REST APIs and Xiaozhi WebSocket protocol."""

from typing import Any, Optional
from pydantic import BaseModel, Field


# ── Xiaozhi WebSocket Protocol ────────────────────────────────


class AudioParams(BaseModel):
    format: str = "opus"
    sample_rate: int = 24000
    channels: int = 1
    frame_duration: int = 60


class ServerHello(BaseModel):
    type: str = "hello"
    transport: str = "websocket"
    session_id: str
    audio_params: AudioParams


# ── Payments (PayOS & VietQR) ─────────────────────────────────


class PayOSCreateRequest(BaseModel):
    amount: int = Field(..., gt=0, description="Số tiền thanh toán (VND)")
    description: str = Field(..., min_length=1, max_length=25, description="Nội dung chuyển khoản (tối đa 25 ký tự cho PayOS)")
    order_code: Optional[int] = Field(default=None, description="Mã đơn hàng (số nguyên dương, tự sinh nếu bỏ trống)")
    device_id: Optional[str] = Field(default=None, description="ID loa ESP32-C3 sẽ phát thông báo (bỏ trống để phát tất cả loa đang kết nối)")
    return_url: Optional[str] = None
    cancel_url: Optional[str] = None


class PayOSCreateResponse(BaseModel):
    order_code: int
    amount: int
    description: str
    checkout_url: str
    qr_code: str
    payment_link_id: str
    device_id: Optional[str] = None


class VietQRGenerateRequest(BaseModel):
    amount: int = Field(..., ge=0, description="Số tiền thanh toán (VND)")
    content: str = Field(..., min_length=1, max_length=50, description="Nội dung chuyển khoản")
    bank_id: Optional[str] = Field(default=None, description="Mã ngân hàng (VD: MB, VCB, TCB). Mặc định lấy từ VIETQR_BANK_ID")
    account_no: Optional[str] = Field(default=None, description="Số tài khoản. Mặc định lấy từ VIETQR_ACCOUNT_NO")
    account_name: Optional[str] = Field(default=None, description="Tên chủ tài khoản. Mặc định lấy từ VIETQR_ACCOUNT_NAME")
    device_id: Optional[str] = Field(default=None, description="ID loa ESP32-C3 gắn với giao dịch này")


class VietQRGenerateResponse(BaseModel):
    bank_id: str
    account_no: str
    account_name: str
    amount: int
    content: str
    qr_url: str
    device_id: Optional[str] = None


# ── Webhooks & Transactions ───────────────────────────────────


class WebhookResponse(BaseModel):
    success: bool = True
    message: str = "ok"
    announced: bool = False
    target_devices: list[str] = Field(default_factory=list)
    announcement_text: Optional[str] = None


class TransactionRecord(BaseModel):
    id: int
    provider: str
    transaction_id: str
    order_code: Optional[int] = None
    amount: int
    description: str
    sender_name: str = ""
    device_id: Optional[str] = None
    announcement_text: str = ""
    created_at: str


# ── Speaker Control ───────────────────────────────────────────


class AnnounceRequest(BaseModel):
    text: Optional[str] = Field(default=None, description="Nội dung đọc trực tiếp ra loa")
    amount: Optional[int] = Field(default=None, gt=0, description="Hoặc truyền số tiền để tạo câu thông báo giao dịch mẫu")
    sender_name: Optional[str] = Field(default=None, description="Tên người chuyển (tuỳ chọn khi dùng amount)")
    description: Optional[str] = Field(default=None, description="Nội dung chuyển khoản (tuỳ chọn)")
    device_id: Optional[str] = Field(default=None, description="ID loa cụ thể, bỏ trống để broadcast tất cả loa")
    play_chime: Optional[bool] = Field(default=None, description="Phát âm báo ting-ting trước khi đọc")


class AnnounceResponse(BaseModel):
    success: bool
    announcement_text: str
    queued_devices: list[str]


class DeviceInfo(BaseModel):
    device_id: str
    client_id: str
    session_id: str
    protocol_version: int
    is_speaking: bool
    queue_size: int
    connected_at: str


class HealthResponse(BaseModel):
    status: str = "ok"
    connected_devices: int
    devices: list[str]
    extra: dict[str, Any] = Field(default_factory=dict)
