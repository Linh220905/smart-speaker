"""Centralized configuration loaded from .env."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Server
    host: str = "0.0.0.0"
    port: int = 8000
    environment: str = "development"
    database_path: str = "./data/smartspeaker.db"

    # PayOS
    payos_client_id: str = ""
    payos_api_key: str = ""
    payos_checksum_key: str = ""
    payos_return_url: str = "http://localhost:3000/payments/payos/return"
    payos_cancel_url: str = "http://localhost:3000/payments/payos/cancel"

    # VietQR
    vietqr_bank_id: str = "MB"
    vietqr_account_no: str = ""
    vietqr_account_name: str = ""

    # Webhook
    webhook_secret: str = ""

    # Audio Output (Xiaozhi ESP32-C3: Opus 24kHz mono 60ms)
    audio_output_sample_rate: int = 24000
    audio_output_channels: int = 1
    audio_output_frame_duration_ms: int = 60
    audio_output_opus_bitrate: int = 48000

    # TTS
    tts_voice: str = "vi-VN-HoaiMyNeural"
    tts_rate: str = "+0%"
    play_payment_chime: bool = True

    @property
    def audio_output_frame_size(self) -> int:
        """Number of PCM samples per Opus frame (24000 * 60 / 1000 = 1440)."""
        return self.audio_output_sample_rate * self.audio_output_frame_duration_ms // 1000


@lru_cache
def get_settings() -> Settings:
    return Settings()
