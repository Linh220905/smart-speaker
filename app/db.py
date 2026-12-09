"""Lightweight SQLite persistence for payment orders and webhook transactions."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.config import get_settings


def _get_conn() -> sqlite3.Connection:
    settings = get_settings()
    db_path = Path(settings.database_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create tables if they do not exist."""
    with _get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS payment_orders (
                order_code INTEGER PRIMARY KEY,
                provider TEXT NOT NULL,
                amount INTEGER NOT NULL,
                description TEXT NOT NULL,
                device_id TEXT,
                status TEXT NOT NULL DEFAULT 'PENDING',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL,
                transaction_id TEXT NOT NULL UNIQUE,
                order_code INTEGER,
                amount INTEGER NOT NULL,
                description TEXT NOT NULL,
                sender_name TEXT NOT NULL DEFAULT '',
                device_id TEXT,
                announcement_text TEXT NOT NULL DEFAULT '',
                raw_payload TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS speakers (
                device_id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                qr_prefix TEXT NOT NULL DEFAULT '',
                last_seen_at TEXT NOT NULL
            );
            """
        )


def save_payment_order(
    *,
    order_code: int,
    provider: str,
    amount: int,
    description: str,
    device_id: Optional[str] = None,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO payment_orders
                (order_code, provider, amount, description, device_id, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'PENDING', ?)
            """,
            (order_code, provider, amount, description, device_id, now),
        )


def get_device_for_order(order_code: Optional[int]) -> Optional[str]:
    if order_code is None:
        return None
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT device_id FROM payment_orders WHERE order_code = ?",
            (order_code,),
        ).fetchone()
        return row["device_id"] if row else None


def mark_order_paid(order_code: Optional[int]) -> None:
    if order_code is None:
        return
    with _get_conn() as conn:
        conn.execute(
            "UPDATE payment_orders SET status = 'PAID' WHERE order_code = ?",
            (order_code,),
        )


def transaction_exists(transaction_id: str) -> bool:
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM transactions WHERE transaction_id = ?",
            (transaction_id,),
        ).fetchone()
        return row is not None


def save_transaction(
    *,
    provider: str,
    transaction_id: str,
    order_code: Optional[int],
    amount: int,
    description: str,
    sender_name: str,
    device_id: Optional[str],
    announcement_text: str,
    raw_payload: dict[str, Any],
) -> bool:
    """Save transaction idempotently. Returns True if newly inserted, False if duplicate."""
    now = datetime.now(timezone.utc).isoformat()
    try:
        with _get_conn() as conn:
            conn.execute(
                """
                INSERT INTO transactions (
                    provider, transaction_id, order_code, amount, description,
                    sender_name, device_id, announcement_text, raw_payload, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    provider,
                    transaction_id,
                    order_code,
                    amount,
                    description,
                    sender_name,
                    device_id,
                    announcement_text,
                    json.dumps(raw_payload, ensure_ascii=False),
                    now,
                ),
            )
        return True
    except sqlite3.IntegrityError:
        return False


def list_transactions(limit: int = 50) -> list[dict[str, Any]]:
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, provider, transaction_id, order_code, amount, description,
                   sender_name, device_id, announcement_text, created_at
            FROM transactions
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]


def upsert_speaker(device_id: str, *, name: str = "", qr_prefix: str = "") -> None:
    """Register or update an ESP32-C3 speaker record."""
    now = datetime.now(timezone.utc).isoformat()
    with _get_conn() as conn:
        existing = conn.execute(
            "SELECT name, qr_prefix FROM speakers WHERE device_id = ?",
            (device_id,),
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE speakers
                SET name = COALESCE(NULLIF(?, ''), name),
                    qr_prefix = COALESCE(NULLIF(?, ''), qr_prefix),
                    last_seen_at = ?
                WHERE device_id = ?
                """,
                (name, qr_prefix.upper(), now, device_id),
            )
        else:
            conn.execute(
                """
                INSERT INTO speakers (device_id, name, qr_prefix, last_seen_at)
                VALUES (?, ?, ?, ?)
                """,
                (device_id, name or device_id, qr_prefix.upper(), now),
            )


def find_device_by_description(description: str) -> Optional[str]:
    """Match a transfer description against registered speaker qr_prefix values."""
    if not description:
        return None
    desc_upper = description.upper()
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT device_id, qr_prefix FROM speakers WHERE qr_prefix != ''"
        ).fetchall()
        for row in rows:
            if row["qr_prefix"] in desc_upper:
                return row["device_id"]
    return None
