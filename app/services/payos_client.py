"""PayOS payment client — create payment link, query status, cancel, and verify webhook.

Adapted from SAAS/backend/app/services/payos_client.py using the official PayOS SDK.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import Any

from payos import PayOS as PayOSSDK
from payos.types import CreatePaymentLinkRequest

from app.config import get_settings

logger = logging.getLogger(__name__)


def get_payos_sdk() -> PayOSSDK:
    """Initialize PayOS SDK with credentials from .env."""
    settings = get_settings()
    if not (settings.payos_client_id and settings.payos_api_key and settings.payos_checksum_key):
        raise ValueError("Missing PAYOS_CLIENT_ID, PAYOS_API_KEY, or PAYOS_CHECKSUM_KEY in .env")
    return PayOSSDK(
        client_id=settings.payos_client_id,
        api_key=settings.payos_api_key,
        checksum_key=settings.payos_checksum_key,
    )


def generate_order_code() -> int:
    """Generate a unique positive integer order code compatible with PayOS."""
    return int(time.time() * 1000) % 9_000_000_000 + 1_000_000_000


def create_payment_link(
    *,
    order_code: int,
    amount: int,
    description: str,
    return_url: str | None = None,
    cancel_url: str | None = None,
) -> dict[str, Any]:
    """Create PayOS payment link and return checkout_url + qr_code."""
    sdk = get_payos_sdk()
    settings = get_settings()

    payment_data = CreatePaymentLinkRequest(
        order_code=order_code,
        amount=amount,
        description=description,
        return_url=return_url or settings.payos_return_url,
        cancel_url=cancel_url or settings.payos_cancel_url,
    )

    response = sdk.payment_requests.create(payment_data)
    return {
        "order_code": response.order_code,
        "amount": amount,
        "description": description,
        "checkout_url": response.checkout_url,
        "qr_code": response.qr_code,
        "payment_link_id": response.payment_link_id,
    }


def get_payment_info(order_code: int) -> dict[str, Any] | None:
    """Query PayOS for payment request status."""
    sdk = get_payos_sdk()
    try:
        response = sdk.payment_requests.get(order_code)
        if response is None:
            return None
        return {
            "order_code": response.order_code,
            "status": response.status,
            "amount": response.amount,
            "amount_paid": getattr(response, "amount_paid", 0),
            "description": getattr(response, "description", ""),
            "checkout_url": getattr(response, "checkout_url", ""),
        }
    except Exception as exc:
        logger.warning("PayOS get_payment_info failed for %d: %s", order_code, exc)
        return None


def cancel_payment(order_code: int, reason: str | None = None) -> dict[str, Any] | None:
    """Cancel a PayOS payment request."""
    sdk = get_payos_sdk()
    try:
        response = sdk.payment_requests.cancel(order_code, cancellation_reason=reason)
        return {"order_code": response.order_code, "status": response.status}
    except Exception as exc:
        logger.warning("PayOS cancel_payment failed for %d: %s", order_code, exc)
        return None


def confirm_webhook(webhook_url: str) -> dict[str, Any]:
    """Register/confirm webhook URL with PayOS API."""
    sdk = get_payos_sdk()
    result = sdk.webhooks.confirm(webhook_url)
    return {"webhook_url": webhook_url, "result": str(result)}


def _verify_signature_manual(webhook_body: dict[str, Any], checksum_key: str) -> bool:
    """Verify PayOS HMAC-SHA256 signature directly over sorted data fields."""
    signature = str(webhook_body.get("signature", "")).strip().lower()
    data = webhook_body.get("data")
    if not signature or not isinstance(data, dict) or not checksum_key:
        return False

    parts = []
    for key in sorted(data.keys()):
        val = data[key]
        if val is None or val == "null" or val == "undefined":
            val_str = ""
        elif isinstance(val, bool):
            val_str = "true" if val else "false"
        else:
            val_str = str(val)
        parts.append(f"{key}={val_str}")

    canonical = "&".join(parts)
    expected = hmac.new(
        checksum_key.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest().lower()
    return hmac.compare_digest(expected, signature)


def verify_webhook(webhook_body: dict[str, Any]) -> dict[str, Any] | None:
    """Verify PayOS webhook signature and return normalized transaction dict.

    Returns None if signature verification fails.
    """
    settings = get_settings()
    try:
        sdk = get_payos_sdk()
        webhook_data = sdk.webhooks.verify(webhook_body)
        return {
            "order_code": webhook_data.order_code,
            "amount": int(webhook_data.amount),
            "description": webhook_data.description or "",
            "transaction_id": str(webhook_data.reference or webhook_data.order_code),
            "account_number": webhook_data.account_number or "",
            "transaction_time": webhook_data.transaction_date_time or "",
            "counter_account_name": getattr(webhook_data, "counter_account_name", "") or "",
        }
    except Exception as exc:
        logger.warning("PayOS SDK verify failed (%s); trying manual HMAC check", exc)
        if _verify_signature_manual(webhook_body, settings.payos_checksum_key):
            data = webhook_body.get("data") or {}
            return {
                "order_code": data.get("orderCode"),
                "amount": int(data.get("amount", 0)),
                "description": str(data.get("description", "") or ""),
                "transaction_id": str(data.get("reference") or data.get("orderCode") or ""),
                "account_number": str(data.get("accountNumber", "") or ""),
                "transaction_time": str(data.get("transactionDateTime", "") or ""),
                "counter_account_name": str(data.get("counterAccountName", "") or ""),
            }
        logger.error("PayOS webhook signature verification failed")
        return None
