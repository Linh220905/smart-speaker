"""Generate pre-recorded Vietnamese female audio chunks using Google Cloud/Vertex Chirp3-HD TTS.

Uses vi-VN-Chirp3-HD-Aoede (studio-grade female Vietnamese voice) at LINEAR16 24kHz mono.
Deterministic, crisp, zero clipping/hallucination.

Usage:
    python scripts/generate_chunks.py
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.request
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_env_file = ROOT / ".env"
if _env_file.exists():
    for _line in _env_file.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from app.audio.chunk_synthesizer import DEFAULT_CHUNKS_DIR, TOKEN_TEXT_MAP

SAMPLE_RATE = 24000
TTS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"


def _generate_one(
    api_key: str,
    voice_name: str,
    speaking_rate: float,
    token: str,
    text: str,
    out_dir: Path,
) -> None:
    payload = {
        "input": {"text": text},
        "voice": {
            "languageCode": "vi-VN",
            "name": voice_name,
        },
        "audioConfig": {
            "audioEncoding": "LINEAR16",
            "sampleRateHertz": SAMPLE_RATE,
            "speakingRate": speaking_rate,
        },
    }

    url = f"{TTS_URL}?key={api_key}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    wav_bytes = base64.b64decode(data["audioContent"])
    wav_path = out_dir / f"{token}.wav"
    wav_path.write_bytes(wav_bytes)

    with wave.open(str(wav_path), "rb") as wf:
        dur_ms = wf.getnframes() / wf.getframerate() * 1000
    print(f"  [OK] {token:10s} ('{text}') -> {wav_path.name} ({dur_ms:.0f} ms)")


def main() -> None:
    api_key = os.getenv("GOOGLE_TTS_API_KEY", "").strip()
    voice_name = os.getenv("GOOGLE_TTS_VOICE", "vi-VN-Chirp3-HD-Aoede").strip()
    speaking_rate = float(os.getenv("GOOGLE_TTS_SPEAKING_RATE", "1.15"))

    if not api_key:
        raise RuntimeError("Missing GOOGLE_TTS_API_KEY in .env")

    DEFAULT_CHUNKS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Generating {len(TOKEN_TEXT_MAP)} female Vietnamese chunks ({voice_name}, rate={speaking_rate})...")

    for token, text in TOKEN_TEXT_MAP.items():
        _generate_one(api_key, voice_name, speaking_rate, token, text, DEFAULT_CHUNKS_DIR)

    print(f"Done! All female chunks saved to {DEFAULT_CHUNKS_DIR}")


if __name__ == "__main__":
    main()
