"""VietQR client — generate VietQR image URL / base64 via api.vietqr.io.

Adapted from SAAS/backend/app/services/vietqr_client.py with async httpx support.
"""

from __future__ import annotations

import logging
import urllib.parse

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)


async def generate_vietqr(
    *,
    bank_id: str | None = None,
    account_no: str | None = None,
    account_name: str | None = None,
    amount: int,
    content: str,
) -> dict[str, str | int]:
    """Generate VietQR image URL via api.vietqr.io (with img.vietqr.io static fallback)."""
    settings = get_settings()
    resolved_bank = (bank_id or settings.vietqr_bank_id).strip()
    resolved_account = (account_no or settings.vietqr_account_no).strip()
    resolved_name = (account_name or settings.vietqr_account_name).strip()

    if not resolved_bank or not resolved_account:
        raise ValueError(
            "Missing VietQR bank_id or account_no. Pass them in the request or set VIETQR_BANK_ID & VIETQR_ACCOUNT_NO in .env"
        )

    try:
        qr_url = await _generate_v2(resolved_bank, resolved_account, amount, content)
    except Exception as exc:
        logger.warning("VietQR v2 API failed (%s); falling back to static img.vietqr.io URL", exc)
        qr_url = _generate_static_url(
            resolved_bank, resolved_account, resolved_name, amount, content
        )

    return {
        "bank_id": resolved_bank,
        "account_no": resolved_account,
        "account_name": resolved_name,
        "amount": amount,
        "content": content,
        "qr_url": qr_url,
    }


async def _generate_v2(bank_id: str, account_no: str, amount: int, content: str) -> str:
    params = urllib.parse.urlencode(
        {
            "bank": bank_id,
            "account": account_no,
            "amount": amount,
            "content": content,
            "format": "png",
        }
    )
    url = f"https://api.vietqr.io/v2/generate?{params}"
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(url)
        resp.raise_for_status()
        data = resp.json()

    if data.get("code") == "00" and data.get("data", {}).get("imageData"):
        return f"data:image/png;base64,{data['data']['imageData']}"

    raise ValueError(f"VietQR API error: {data.get('code', 'unknown')}")


def _generate_static_url(
    bank_id: str,
    account_no: str,
    account_name: str,
    amount: int,
    content: str,
) -> str:
    params: dict[str, str | int] = {}
    if amount > 0:
        params["amount"] = amount
    if content:
        params["addInfo"] = content
    if account_name:
        params["accountName"] = account_name
    query = urllib.parse.urlencode(params)
    base = f"https://img.vietqr.io/image/{bank_id}-{account_no}-compact2.png"
    return f"{base}?{query}" if query else base


def build_static_speaker_qr(
    *,
    bank_id: str | None = None,
    account_no: str | None = None,
    account_name: str | None = None,
    content: str = "",
    template: str = "print",
) -> dict[str, str]:
    """Build a single static VietQR URL (no fixed amount) to print and stick on the speaker."""
    settings = get_settings()
    resolved_bank = (bank_id or settings.vietqr_bank_id).strip()
    resolved_account = (account_no or settings.vietqr_account_no).strip()
    resolved_name = (account_name or settings.vietqr_account_name).strip()

    if not resolved_bank or not resolved_account:
        raise ValueError(
            "Thiếu VIETQR_BANK_ID hoặc VIETQR_ACCOUNT_NO. Hãy điền trong .env hoặc truyền query params."
        )

    params: dict[str, str] = {}
    if content.strip():
        params["addInfo"] = content.strip()
    if resolved_name:
        params["accountName"] = resolved_name

    query = urllib.parse.urlencode(params)
    safe_template = template if template in ("print", "compact2", "compact", "qr_only") else "print"
    base = f"https://img.vietqr.io/image/{resolved_bank}-{resolved_account}-{safe_template}.png"
    qr_url = f"{base}?{query}" if query else base

    return {
        "bank_id": resolved_bank,
        "account_no": resolved_account,
        "account_name": resolved_name,
        "content": content.strip(),
        "qr_url": qr_url,
    }
