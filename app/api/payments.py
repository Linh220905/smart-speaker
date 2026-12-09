"""Payment creation and status endpoints for PayOS and VietQR."""

from __future__ import annotations

import html
import logging
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app import db
from app.models import (
    PayOSCreateRequest,
    PayOSCreateResponse,
    VietQRGenerateRequest,
    VietQRGenerateResponse,
)
from app.services import payos_client, vietqr_client

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/payments", tags=["Payments"])


@router.post("/payos/create", response_model=PayOSCreateResponse)
async def create_payos_payment(body: PayOSCreateRequest) -> PayOSCreateResponse:
    """Tạo link thanh toán + mã QR PayOS.

    Nếu truyền `device_id`, khi PayOS gọi webhook hệ thống sẽ tự động phát loa đúng thiết bị đó.
    """
    order_code = body.order_code or payos_client.generate_order_code()
    try:
        result = payos_client.create_payment_link(
            order_code=order_code,
            amount=body.amount,
            description=body.description,
            return_url=body.return_url,
            cancel_url=body.cancel_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("PayOS create payment failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"PayOS error: {exc}") from exc

    db.save_payment_order(
        order_code=result["order_code"],
        provider="payos",
        amount=body.amount,
        description=body.description,
        device_id=body.device_id,
    )

    return PayOSCreateResponse(
        order_code=result["order_code"],
        amount=body.amount,
        description=body.description,
        checkout_url=result["checkout_url"],
        qr_code=result["qr_code"],
        payment_link_id=result["payment_link_id"],
        device_id=body.device_id,
    )


@router.get("/payos/{order_code}")
async def get_payos_payment(order_code: int) -> dict:
    """Kiểm tra trạng thái đơn hàng trên PayOS."""
    info = payos_client.get_payment_info(order_code)
    if not info:
        raise HTTPException(status_code=404, detail="Payment order not found on PayOS")
    return info


@router.post("/payos/{order_code}/cancel")
async def cancel_payos_payment(order_code: int, reason: str | None = None) -> dict:
    """Huỷ link thanh toán PayOS."""
    result = payos_client.cancel_payment(order_code, reason=reason)
    if not result:
        raise HTTPException(status_code=400, detail="Unable to cancel PayOS payment order")
    return result


@router.post("/vietqr/generate", response_model=VietQRGenerateResponse)
async def generate_vietqr_payment(body: VietQRGenerateRequest) -> VietQRGenerateResponse:
    """Tạo ảnh mã VietQR (dùng api.vietqr.io/v2/generate, fallback img.vietqr.io)."""
    try:
        result = await vietqr_client.generate_vietqr(
            bank_id=body.bank_id,
            account_no=body.account_no,
            account_name=body.account_name,
            amount=body.amount,
            content=body.content,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("VietQR generate failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"VietQR error: {exc}") from exc

    return VietQRGenerateResponse(
        bank_id=str(result["bank_id"]),
        account_no=str(result["account_no"]),
        account_name=str(result["account_name"]),
        amount=int(result["amount"]),
        content=str(result["content"]),
        qr_url=str(result["qr_url"]),
        device_id=body.device_id,
    )


class ConfirmWebhookRequest(BaseModel):
    webhook_url: str


@router.post("/payos/confirm-webhook")
async def confirm_payos_webhook(body: ConfirmWebhookRequest) -> dict:
    """Đăng ký/xác nhận URL webhook với PayOS (VD: https://domain-cua-ban/api/v1/webhooks/payos)."""
    try:
        return payos_client.confirm_webhook(body.webhook_url.strip())
    except Exception as exc:
        logger.error("PayOS confirm_webhook failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"PayOS confirm webhook error: {exc}") from exc


@router.get("/static-qr")
async def get_static_speaker_qr(
    bank_id: str | None = Query(default=None, description="Mã ngân hàng (VD: MB, VCB, ACB). Mặc định lấy từ .env"),
    account_no: str | None = Query(default=None, description="Số tài khoản nhận tiền. Mặc định lấy từ .env"),
    account_name: str | None = Query(default=None, description="Tên chủ tài khoản. Mặc định lấy từ .env"),
    content: str = Query(default="", description="Nội dung mặc định (tuỳ chọn, VD: LOA01 để phân biệt nhiều loa)"),
    template: str = Query(default="print", description="print | compact2 | compact | qr_only"),
    device_id: str | None = Query(default=None, description="Gắn mã prefix `content` cho loa cụ thể"),
) -> dict:
    """Tạo 1 mã VietQR tĩnh (không cố định số tiền) để in dán lên loa — khách quét nhập số tiền tuỳ ý."""
    try:
        qr = vietqr_client.build_static_speaker_qr(
            bank_id=bank_id,
            account_no=account_no,
            account_name=account_name,
            content=content,
            template=template,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if device_id and content.strip():
        db.upsert_speaker(device_id=device_id.strip(), qr_prefix=content.strip())

    return qr


@router.get("/static-qr/print", response_class=HTMLResponse)
async def print_static_speaker_qr(
    bank_id: str | None = Query(default=None),
    account_no: str | None = Query(default=None),
    account_name: str | None = Query(default=None),
    content: str = Query(default=""),
    shop_name: str = Query(default="QUÉT MÃ THANH TOÁN"),
    template: str = Query(default="compact2"),
) -> HTMLResponse:
    """Trang in tem QR dán trực tiếp lên loa (mở trình duyệt và nhấn Ctrl+P)."""
    try:
        qr = vietqr_client.build_static_speaker_qr(
            bank_id=bank_id,
            account_no=account_no,
            account_name=account_name,
            content=content,
            template=template,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    safe_shop = html.escape(shop_name)
    safe_bank = html.escape(qr["bank_id"])
    safe_acc = html.escape(qr["account_no"])
    safe_name = html.escape(qr["account_name"])
    safe_url = html.escape(qr["qr_url"])

    page = f"""<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8" />
  <title>In mã QR dán loa - {safe_shop}</title>
  <style>
    * {{ box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }}
    body {{ display: flex; flex-direction: column; align-items: center; justify-content: center; min-height: 100vh; margin: 0; background: #f4f6f9; }}
    .card {{ width: 320px; background: #fff; border: 2px solid #0f172a; border-radius: 18px; padding: 20px 18px; text-align: center; box-shadow: 0 10px 30px rgba(0,0,0,0.08); }}
    .title {{ font-size: 18px; font-weight: 800; color: #0f172a; margin: 0 0 6px; letter-spacing: 0.3px; }}
    .sub {{ font-size: 12px; color: #475569; margin: 0 0 12px; }}
    .qr {{ width: 100%; border-radius: 10px; display: block; }}
    .info {{ margin-top: 10px; font-size: 13px; color: #1e293b; line-height: 1.5; }}
    .acc {{ font-size: 15px; font-weight: 700; letter-spacing: 0.5px; }}
    .btn {{ margin-top: 16px; padding: 10px 20px; border: none; border-radius: 10px; background: #0f172a; color: #fff; font-weight: 600; cursor: pointer; }}
    @media print {{ body {{ background: #fff; }} .btn {{ display: none; }} .card {{ box-shadow: none; }} }}
  </style>
</head>
<body>
  <div class="card">
    <h1 class="title">{safe_shop}</h1>
    <p class="sub">Quét VietQR bằng mọi ứng dụng ngân hàng</p>
    <img class="qr" src="{safe_url}" alt="VietQR" />
    <div class="info">
      <div>Ngân hàng: <strong>{safe_bank}</strong></div>
      <div class="acc">STK: {safe_acc}</div>
      {f'<div>Chủ TK: <strong>{safe_name}</strong></div>' if safe_name else ''}
    </div>
  </div>
  <button class="btn" onclick="window.print()">In tem QR dán lên loa (Ctrl+P)</button>
</body>
</html>"""
    return HTMLResponse(content=page)
