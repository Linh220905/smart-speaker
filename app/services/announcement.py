"""Format payment webhook events into clear, natural Vietnamese TTS announcements."""

from __future__ import annotations


def format_vnd(amount: int) -> str:
    """Format integer VND with dot thousand separators (e.g., 150000 -> '150.000')."""
    return f"{int(amount):,}".replace(",", ".")


def build_payment_announcement(
    *,
    amount: int,
    sender_name: str = "",
    description: str = "",
) -> str:
    """Build a concise, natural Vietnamese announcement for the smart speaker."""
    amount_str = format_vnd(amount)
    parts = [f"Đã nhận thanh toán {amount_str} đồng"]

    clean_sender = (sender_name or "").strip()
    if clean_sender:
        parts.append(f"từ {clean_sender}")

    sentence = " ".join(parts) + "."

    clean_desc = (description or "").strip()
    if clean_desc and len(clean_desc) <= 60:
        sentence += f" Nội dung: {clean_desc}."

    return sentence
