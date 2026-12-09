"""Webhook endpoints for PayOS and VietQR -> trigger realtime ESP32-C3 audio announcement."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app import db
from app.audio.chunk_synthesizer import amount_to_tokens, tokens_to_text
from app.config import get_settings
from app.models import WebhookResponse
from app.services import payos_client
from app.websocket.manager import speaker_manager

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/webhooks", tags=["Webhooks"])


@router.post("/payos", response_model=WebhookResponse)
async def payos_webhook(request: Request) -> WebhookResponse:
    """Nhận webhook thanh toán từ PayOS, verify chữ ký và phát thông báo realtime xuống ESP32-C3."""
    try:
        body: dict[str, Any] = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    # PayOS sends a test ping (often orderCode=123 or empty data) when confirming webhook URL
    data = body.get("data")
    if not isinstance(data, dict) or not data:
        logger.info("PayOS webhook ping received (no data)")
        return WebhookResponse(success=True, message="Webhook URL verified")

    if data.get("orderCode") == 123 and data.get("description") in ("VQRIO123", ""):
        logger.info("PayOS dashboard test webhook received (orderCode=123)")
        return WebhookResponse(success=True, message="PayOS test webhook accepted")

    verified = payos_client.verify_webhook(body)
    if not verified:
        raise HTTPException(status_code=400, detail="Invalid PayOS webhook signature")

    if str(body.get("code", "00")) != "00" and not body.get("success", False):
        return WebhookResponse(success=True, message="Ignored non-success PayOS event")

    amount = int(verified.get("amount", 0))
    if amount <= 0:
        return WebhookResponse(success=True, message="Ignored zero-amount event")

    order_code = verified.get("order_code")
    transaction_id = verified.get("transaction_id") or f"payos-{order_code}"
    description = verified.get("description", "")
    sender_name = verified.get("counter_account_name", "")
    target_device = (
        db.get_device_for_order(order_code)
        or db.find_device_by_description(description)
    )

    announcement = tokens_to_text(amount_to_tokens(amount))

    inserted = db.save_transaction(
        provider="payos",
        transaction_id=transaction_id,
        order_code=order_code,
        amount=amount,
        description=description,
        sender_name=sender_name,
        device_id=target_device,
        announcement_text=announcement,
        raw_payload=body,
    )
    if not inserted:
        logger.info("Duplicate PayOS webhook ignored: txn=%s", transaction_id)
        return WebhookResponse(success=True, message="Duplicate transaction ignored", announced=False)

    db.mark_order_paid(order_code)

    queued_devices = await speaker_manager.enqueue_announcement(
        announcement,
        amount=amount,
        device_id=target_device,
    )
    logger.info(
        "PayOS webhook processed: order=%s amount=%d -> devices=%s",
        order_code,
        amount,
        queued_devices,
    )

    return WebhookResponse(
        success=True,
        message="Payment received and queued for speaker playback",
        announced=bool(queued_devices),
        target_devices=queued_devices,
        announcement_text=announcement,
    )


def _verify_vietqr_webhook_secret(body: dict[str, Any], headers: dict[str, str]) -> bool:
    """Verify VietQR/Casso/SePay webhook authenticity using WEBHOOK_SECRET."""
    settings = get_settings()
    secret = settings.webhook_secret.strip()
    if not secret:
        return settings.environment != "production"

    # 1. Direct header token: X-Webhook-Secret or Authorization: Apikey <secret> / Bearer <secret>
    header_secret = headers.get("x-webhook-secret", "").strip()
    if header_secret and hmac.compare_digest(header_secret, secret):
        return True

    auth_header = headers.get("authorization", "").strip()
    if auth_header:
        if hmac.compare_digest(auth_header, secret):
            return True
        auth_lower = auth_header.lower()
        for prefix in ("apikey ", "bearer "):
            if auth_lower.startswith(prefix):
                token = auth_header[len(prefix) :].strip()
                if hmac.compare_digest(token, secret):
                    return True

    # 2. Body token (SePay style)
    body_token = str(body.get("token", "")).strip()
    if body_token and hmac.compare_digest(body_token, secret):
        return True

    # 3. Casso HMAC-SHA256 signature
    casso_sig = headers.get("x-casso-signature", "").strip().lower()
    if casso_sig:
        body_str = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        expected = hmac.new(secret.encode("utf-8"), body_str.encode("utf-8"), hashlib.sha256).hexdigest().lower()
        if hmac.compare_digest(expected, casso_sig):
            return True

    return False


@router.post("/vietqr", response_model=WebhookResponse)
async def vietqr_webhook(request: Request) -> WebhookResponse:
    """Nhận webhook giao dịch chuyển khoản VietQR (tương thích SePay / Casso / custom bank webhook)
    và stream audio thông báo realtime xuống ESP32-C3.
    """
    try:
        body: dict[str, Any] = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    headers = {k.lower(): v for k, v in request.headers.items()}
    if not _verify_vietqr_webhook_secret(body, headers):
        raise HTTPException(status_code=401, detail="Invalid VietQR webhook signature/token")

    # Ignore outgoing transfers (SePay sends transferType="out" for money out)
    if str(body.get("transferType", "")).lower() == "out":
        return WebhookResponse(success=True, message="Ignored outgoing transfer")

    amount = int(body.get("amount") or body.get("transferAmount") or 0)
    if amount <= 0:
        return WebhookResponse(success=True, message="Ignored zero-amount event")

    transaction_id = str(
        body.get("transaction_id")
        or body.get("transactionID")
        or body.get("referenceCode")
        or body.get("sepay_id")
        or body.get("id")
        or ""
    ).strip()
    if not transaction_id:
        raise HTTPException(status_code=400, detail="Missing transaction_id / referenceCode / id")

    description = str(body.get("description") or body.get("content") or "").strip()
    sender_name = str(
        body.get("sender_name") or body.get("counterAccountName") or ""
    ).strip()
    target_device = (
        body.get("device_id")
        or db.find_device_by_description(description)
        or None
    )

    announcement = tokens_to_text(amount_to_tokens(amount))

    inserted = db.save_transaction(
        provider="vietqr",
        transaction_id=transaction_id,
        order_code=None,
        amount=amount,
        description=description,
        sender_name=sender_name,
        device_id=target_device,
        announcement_text=announcement,
        raw_payload=body,
    )
    if not inserted:
        logger.info("Duplicate VietQR webhook ignored: txn=%s", transaction_id)
        return WebhookResponse(success=True, message="Duplicate transaction ignored", announced=False)

    queued_devices = await speaker_manager.enqueue_announcement(
        announcement,
        amount=amount,
        device_id=target_device,
    )
    logger.info(
        "VietQR webhook processed: txn=%s amount=%d -> devices=%s",
        transaction_id,
        amount,
        queued_devices,
    )

    return WebhookResponse(
        success=True,
        message="VietQR transaction received and queued for speaker playback",
        announced=bool(queued_devices),
        target_devices=queued_devices,
        announcement_text=announcement,
    )
