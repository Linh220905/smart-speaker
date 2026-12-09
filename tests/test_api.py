"""Integration tests for SmartSpeaker API (PayOS/VietQR webhooks + Xiaozhi WebSocket Opus stream)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import AsyncGenerator

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.websocket.manager import speaker_manager


def _sign_payos_data(data: dict, checksum_key: str) -> str:
    parts = [f"{k}={'' if data[k] is None else data[k]}" for k in sorted(data.keys())]
    canonical = "&".join(parts)
    return hmac.new(checksum_key.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()


async def _fake_tts_stream(_text: str, **_kwargs) -> AsyncGenerator[bytes, None]:
    """Yield 3 deterministic dummy Opus packets so tests run offline without Edge TTS network."""
    for idx in range(3):
        yield f"OPUS_FRAME_{idx}".encode("ascii")


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    db_file = tmp_path / "test_smartspeaker.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("PAYOS_CHECKSUM_KEY", "test_checksum_secret_123")
    monkeypatch.setenv("WEBHOOK_SECRET", "test_checksum_secret_123")
    monkeypatch.setenv("PLAY_PAYMENT_CHIME", "false")
    get_settings.cache_clear()

    # Patch TTS stream on speaker_manager so tests don't require internet
    monkeypatch.setattr(speaker_manager.tts_service, "synthesize_opus_stream", _fake_tts_stream)
    yield
    get_settings.cache_clear()


def test_health_endpoint():
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["connected_devices"] == 0


def test_xiaozhi_websocket_handshake_and_payos_webhook_realtime_stream():
    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws",
            headers={"device-id": "AA:BB:CC:DD:EE:FF", "client-id": "esp32c3-shop1"},
        ) as ws:
            # 1. Xiaozhi hello handshake
            ws.send_text(
                json.dumps(
                    {
                        "type": "hello",
                        "version": 1,
                        "transport": "websocket",
                        "audio_params": {
                            "format": "opus",
                            "sample_rate": 16000,
                            "channels": 1,
                            "frame_duration": 60,
                        },
                    }
                )
            )
            hello_reply = json.loads(ws.receive_text())
            assert hello_reply["type"] == "hello"
            assert hello_reply["audio_params"]["sample_rate"] == 24000
            assert hello_reply["audio_params"]["frame_duration"] == 60

            # Verify device is listed as connected
            dev_resp = client.get("/api/v1/speaker/devices")
            assert dev_resp.status_code == 200
            assert len(dev_resp.json()) == 1
            assert dev_resp.json()[0]["device_id"] == "AA:BB:CC:DD:EE:FF"

            # 2. Trigger signed PayOS webhook
            data = {
                "orderCode": 99887766,
                "amount": 150000,
                "description": "Thanh toan ca phe",
                "accountNumber": "0123456789",
                "reference": "FT2612090001",
                "transactionDateTime": "2026-12-09 08:30:00",
                "counterAccountName": "NGUYEN VAN A",
            }
            payload = {
                "code": "00",
                "desc": "success",
                "success": True,
                "data": data,
                "signature": _sign_payos_data(data, "test_checksum_secret_123"),
            }
            wh_resp = client.post("/api/v1/webhooks/payos", json=payload)
            assert wh_resp.status_code == 200
            wh_body = wh_resp.json()
            assert wh_body["success"] is True
            assert wh_body["announced"] is True
            assert "một trăm năm mươi nghìn đồng" in wh_body["announcement_text"]
            assert wh_body["target_devices"] == ["AA:BB:CC:DD:EE:FF"]

            # 3. Verify ESP32-C3 receives Xiaozhi TTS start -> sentence_start -> binary Opus frames -> stop
            msg_start = json.loads(ws.receive_text())
            assert msg_start["type"] == "tts" and msg_start["state"] == "start"

            msg_sentence = json.loads(ws.receive_text())
            assert msg_sentence["type"] == "tts" and msg_sentence["state"] == "sentence_start"
            assert "một trăm năm mươi nghìn đồng" in msg_sentence["text"]

            # Drain real Opus binary frames until tts stop
            opus_count = 0
            while True:
                msg = ws.receive()
                if msg.get("bytes"):
                    opus_count += 1
                elif msg.get("text"):
                    parsed = json.loads(msg["text"])
                    assert parsed["type"] == "tts" and parsed["state"] == "stop"
                    break
            assert opus_count > 10

            # 4. Duplicate PayOS webhook must be ignored (idempotency)
            dup_resp = client.post("/api/v1/webhooks/payos", json=payload)
            assert dup_resp.status_code == 200
            assert dup_resp.json()["announced"] is False


def test_vietqr_webhook_and_manual_announce():
    with TestClient(app) as client:
        with client.websocket_connect("/ws?device_id=esp32-qr-01") as ws:
            # Unauthorized VietQR webhook -> 401
            bad_resp = client.post(
                "/api/v1/webhooks/vietqr",
                json={"amount": 50000, "transaction_id": "VQR001", "description": "Tra sua"},
            )
            assert bad_resp.status_code == 401

            # Authorized VietQR / SePay-format webhook (lowercase apikey + transferAmount)
            ok_resp = client.post(
                "/api/v1/webhooks/vietqr",
                headers={"Authorization": "Apikey test_checksum_secret_123"},
                json={
                    "id": 92704,
                    "transferType": "in",
                    "transferAmount": 50000,
                    "content": "Tra sua",
                    "referenceCode": "VQR001",
                    "device_id": "esp32-qr-01",
                },
            )
            assert ok_resp.status_code == 200
            assert ok_resp.json()["announced"] is True

            assert json.loads(ws.receive_text())["state"] == "start"
            sentence = json.loads(ws.receive_text())
            assert "năm mươi nghìn đồng" in sentence["text"]
            opus_count = 0
            while True:
                msg = ws.receive()
                if msg.get("bytes"):
                    opus_count += 1
                elif msg.get("text"):
                    assert json.loads(msg["text"])["state"] == "stop"
                    break
            assert opus_count > 10

            # Check transaction history persisted
            txns = client.get("/api/v1/transactions").json()
            assert len(txns) == 1
            assert txns[0]["provider"] == "vietqr"
            assert txns[0]["amount"] == 50000


def test_static_qr_generation_and_print_page():
    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/payments/static-qr",
            params={
                "bank_id": "MB",
                "account_no": "0123456789",
                "account_name": "NGUYEN VAN A",
                "content": "LOA01",
                "device_id": "AA:BB:CC:DD:EE:FF",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "img.vietqr.io/image/MB-0123456789-print.png" in body["qr_url"]
        assert "addInfo=LOA01" in body["qr_url"]

        html_resp = client.get(
            "/api/v1/payments/static-qr/print",
            params={
                "bank_id": "MB",
                "account_no": "0123456789",
                "account_name": "NGUYEN VAN A",
                "shop_name": "QUÁN CÀ PHÊ",
            },
        )
        assert html_resp.status_code == 200
        assert "text/html" in html_resp.headers["content-type"]
        assert "QUÁN CÀ PHÊ" in html_resp.text
        assert "0123456789" in html_resp.text
