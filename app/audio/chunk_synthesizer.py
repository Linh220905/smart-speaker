"""Zero-delay Vietnamese payment audio synthesizer via pre-recorded PCM chunk concatenation.

Instead of calling a remote TTS API on every webhook (800-1500ms latency),
this module converts any VND amount into Vietnamese word tokens, stitches
pre-recorded 24kHz mono PCM chunks in memory with smooth crossfade (<5ms),
and encodes directly into 60ms Opus frames for Xiaozhi ESP32-C3.
"""

from __future__ import annotations

import logging
import math
import struct
import wave
from pathlib import Path
from typing import Iterator

from app.audio.opus_codec import OpusEncoder, get_payment_chime_opus_frames
from app.config import get_settings

logger = logging.getLogger(__name__)

DEFAULT_CHUNKS_DIR = Path(__file__).resolve().parent / "chunks"

# Mapping token_id -> Vietnamese spoken text (used for generation & display)
TOKEN_TEXT_MAP: dict[str, str] = {
    "da_nhan": "Đã nhận",
    "0": "không",
    "1": "một",
    "2": "hai",
    "3": "ba",
    "4": "bốn",
    "5": "năm",
    "6": "sáu",
    "7": "bảy",
    "8": "tám",
    "9": "chín",
    "muoi_10": "mười",
    "muoi": "mươi",
    "mot_sau": "mốt",
    "lam": "lăm",
    "linh": "linh",
    "tram": "trăm",
    "nghin": "nghìn",
    "trieu": "triệu",
    "ty": "tỷ",
    "dong": "đồng",
}


def _read_three_digits(num: int, *, read_zero_hundred: bool) -> list[str]:
    """Convert a 0..999 group into Vietnamese speech tokens."""
    if num == 0:
        return []

    hundreds = num // 100
    tens = (num % 100) // 10
    ones = num % 10
    tokens: list[str] = []

    if hundreds > 0 or read_zero_hundred:
        tokens.extend([str(hundreds), "tram"])

    if tens == 0:
        if ones > 0:
            if hundreds > 0 or read_zero_hundred:
                tokens.append("linh")
            tokens.append(str(ones))
    elif tens == 1:
        tokens.append("muoi_10")
        if ones == 5:
            tokens.append("lam")
        elif ones > 0:
            tokens.append(str(ones))
    else:
        tokens.extend([str(tens), "muoi"])
        if ones == 1:
            tokens.append("mot_sau")
        elif ones == 5:
            tokens.append("lam")
        elif ones > 0:
            tokens.append(str(ones))

    return tokens


def amount_to_tokens(amount: int, *, include_prefix: bool = True, include_currency: bool = True) -> list[str]:
    """Convert any non-negative VND integer amount into Vietnamese audio chunk tokens.

    Examples:
        30_000    -> ['da_nhan', '3', 'muoi', 'nghin', 'dong']
        155_000   -> ['da_nhan', '1', 'tram', '5', 'muoi', 'lam', 'nghin', 'dong']
        1_205_500 -> ['da_nhan', '1', 'trieu', '2', 'tram', 'linh', '5', 'nghin', '5', 'tram', 'dong']
    """
    if amount < 0:
        raise ValueError("Amount must be non-negative")

    tokens: list[str] = ["da_nhan"] if include_prefix else []

    if amount == 0:
        tokens.append("0")
        if include_currency:
            tokens.append("dong")
        return tokens

    # Split into groups of 3 digits from right to left
    groups: list[int] = []
    remaining = int(amount)
    while remaining > 0:
        groups.append(remaining % 1000)
        remaining //= 1000

    scale_units = ["", "nghin", "trieu", "ty"]
    has_higher_group = False

    for idx in range(len(groups) - 1, -1, -1):
        group_val = groups[idx]
        if group_val == 0:
            continue

        group_tokens = _read_three_digits(group_val, read_zero_hundred=has_higher_group)
        tokens.extend(group_tokens)

        unit = scale_units[idx % len(scale_units)]
        if idx >= len(scale_units) and idx % 3 == 0:
            unit = "ty"
        if unit:
            tokens.append(unit)

        has_higher_group = True

    if include_currency:
        tokens.append("dong")

    return tokens


def tokens_to_text(tokens: list[str]) -> str:
    """Convert token list to human-readable Vietnamese sentence."""
    words = [TOKEN_TEXT_MAP.get(t, t) for t in tokens]
    if not words:
        return ""
    text = " ".join(words)
    return text[0].upper() + text[1:] + "."


def _pcm_to_samples(pcm: bytes) -> list[int]:
    count = len(pcm) // 2
    if count == 0:
        return []
    return list(struct.unpack(f"<{count}h", pcm[: count * 2]))


def _samples_to_pcm(samples: list[int]) -> bytes:
    if not samples:
        return b""
    clamped = [max(-32767, min(32767, int(s))) for s in samples]
    return struct.pack(f"<{len(clamped)}h", *clamped)


def trim_silence(
    samples: list[int],
    *,
    sample_rate: int = 24000,
    threshold_rms: float = 520.0,
    start_pad_ms: int = 4,
    end_pad_ms: int = 10,
) -> list[int]:
    """Tightly trim leading/trailing silence using windowed RMS so words join seamlessly."""
    if not samples:
        return []

    win = max(1, sample_rate // 200)  # 5ms window
    start_idx = 0
    end_idx = len(samples)

    for i in range(0, len(samples), win):
        seg = samples[i : i + win]
        rms = math.sqrt(sum(x * x for x in seg) / len(seg))
        if rms >= threshold_rms:
            start_idx = i
            break

    for i in range(len(samples) - win, -1, -win):
        seg = samples[i : i + win]
        rms = math.sqrt(sum(x * x for x in seg) / len(seg))
        if rms >= threshold_rms:
            end_idx = min(len(samples), i + win)
            break

    start_pad = int(sample_rate * start_pad_ms / 1000)
    end_pad = int(sample_rate * end_pad_ms / 1000)
    start_idx = max(0, start_idx - start_pad)
    end_idx = min(len(samples), end_idx + end_pad)
    return samples[start_idx:end_idx]


def normalize_rms(
    samples: list[int],
    target_rms: float = 4200.0,
    max_peak: int = 25000,
) -> list[int]:
    """Normalize chunk loudness with strict peak ceiling so audio never clips/distorts."""
    if not samples:
        return []
    mean_sq = sum(s * s for s in samples) / len(samples)
    rms = math.sqrt(mean_sq)
    peak = max(abs(s) for s in samples)
    if rms < 50.0 or peak == 0:
        return samples
    rms_gain = min(2.5, target_rms / rms)
    peak_safe_gain = max_peak / peak
    gain = min(rms_gain, peak_safe_gain)
    return [int(s * gain) for s in samples]


DIGIT_TOKENS = {"0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "mot_sau", "lam"}
UNIT_TOKENS = {"tram", "nghin", "trieu", "ty", "muoi", "dong"}


def stitch_samples(
    chunks: list[list[int]],
    tokens: list[str] | None = None,
    *,
    sample_rate: int = 24000,
) -> list[int]:
    """Token-aware concatenation so important digits (e.g. 'một' in 'một trăm') are never swallowed.

    Rules:
    - After 'da_nhan': 35ms clear breath before the leading digit.
    - Digit -> unit ('một' -> 'trăm', 'ba' -> 'mươi', 'năm' -> 'nghìn'):
      10ms micro-gap (no overlap) so final consonants like 'một' stay 100% crisp.
    - Unit -> next digit / unit: gentle 12ms cosine crossfade for smooth cadence.
    """
    if not chunks:
        return []

    tok_list = tokens or [""] * len(chunks)
    out = list(chunks[0])

    for idx in range(1, len(chunks)):
        nxt = chunks[idx]
        if not nxt:
            continue

        prev_tok = tok_list[idx - 1]
        curr_tok = tok_list[idx]

        if prev_tok == "da_nhan":
            gap = int(sample_rate * 0.018)
            out.extend([0] * gap)
            out.extend(nxt)
            continue

        if prev_tok in DIGIT_TOKENS and curr_tok in UNIT_TOKENS:
            # Tiny 6ms anti-click blend: preserves crisp 'một' ending while flowing right into 'trăm'/'triệu'
            overlap = min(int(sample_rate * 0.006), len(out) // 6, len(nxt) // 6)
            if overlap > 1:
                start = len(out) - overlap
                for i in range(overlap):
                    ratio = i / overlap
                    fade_in = 0.5 - 0.5 * math.cos(math.pi * ratio)
                    blended = int(out[start + i] * (1.0 - fade_in) + nxt[i] * fade_in)
                    out[start + i] = max(-32767, min(32767, blended))
                out.extend(nxt[overlap:])
            else:
                out.extend(nxt)
            continue

        # Smooth 22ms cosine crossfade for unit -> next digit transitions
        overlap = min(int(sample_rate * 0.022), len(out) // 4, len(nxt) // 4)
        if overlap > 1:
            start = len(out) - overlap
            for i in range(overlap):
                ratio = i / overlap
                fade_in = 0.5 - 0.5 * math.cos(math.pi * ratio)
                fade_out = 1.0 - fade_in
                blended = int(out[start + i] * fade_out + nxt[i] * fade_in)
                out[start + i] = max(-32767, min(32767, blended))
            out.extend(nxt[overlap:])
        else:
            out.extend(nxt)

    return out


class ChunkAudioSynthesizer:
    """In-memory Vietnamese chunk stitcher -> PCM / Opus frames (<5ms synthesis)."""

    def __init__(self, chunks_dir: Path | None = None) -> None:
        settings = get_settings()
        self.sample_rate = settings.audio_output_sample_rate
        self.chunks_dir = chunks_dir or DEFAULT_CHUNKS_DIR
        self._cache: dict[str, list[int]] = {}
        self.reload()

    def reload(self) -> int:
        """Load all WAV chunks from disk into RAM."""
        self._cache.clear()
        if not self.chunks_dir.exists():
            logger.warning("Audio chunks directory not found: %s", self.chunks_dir)
            return 0

        for wav_path in sorted(self.chunks_dir.glob("*.wav")):
            try:
                with wave.open(str(wav_path), "rb") as wf:
                    raw = wf.readframes(wf.getnframes())
                samples = _pcm_to_samples(raw)
                samples = trim_silence(samples, sample_rate=self.sample_rate)
                samples = normalize_rms(samples)
                self._cache[wav_path.stem] = samples
            except Exception as exc:
                logger.warning("Failed to load chunk %s: %s", wav_path.name, exc)

        logger.info("Loaded %d Vietnamese audio chunks into RAM", len(self._cache))
        return len(self._cache)

    @property
    def is_ready(self) -> bool:
        """True if all required Vietnamese number tokens are loaded."""
        return all(tok in self._cache for tok in TOKEN_TEXT_MAP)

    def synthesize_amount_pcm(self, amount: int) -> tuple[bytes, str]:
        """Stitch pre-recorded chunks for `amount` into raw 24kHz mono int16 PCM."""
        tokens = amount_to_tokens(amount)
        missing = [t for t in tokens if t not in self._cache]
        if missing:
            raise FileNotFoundError(
                f"Missing audio chunks {missing} in {self.chunks_dir}. Run scripts/generate_chunks.py first."
            )

        selected = [self._cache[t] for t in tokens]
        stitched = stitch_samples(selected, tokens=tokens, sample_rate=self.sample_rate)
        # Add 60ms trailing silence so ESP32-C3 DAC finishes cleanly
        stitched.extend([0] * int(self.sample_rate * 0.06))
        return _samples_to_pcm(stitched), tokens_to_text(tokens)

    def synthesize_amount_opus(self, amount: int, *, include_chime: bool = False) -> tuple[list[bytes], str]:
        """Synthesize `amount` directly to 60ms Opus packets ready for WebSocket streaming."""
        pcm, text = self.synthesize_amount_pcm(amount)
        encoder = OpusEncoder()
        frames: list[bytes] = []
        if include_chime:
            frames.extend(get_payment_chime_opus_frames())
        frames.extend(encoder.encode_pcm_stream(pcm))
        return frames, text

    def iter_amount_opus(self, amount: int) -> Iterator[bytes]:
        frames, _ = self.synthesize_amount_opus(amount, include_chime=False)
        yield from frames


_synthesizer: ChunkAudioSynthesizer | None = None


def get_chunk_synthesizer() -> ChunkAudioSynthesizer:
    global _synthesizer
    if _synthesizer is None:
        _synthesizer = ChunkAudioSynthesizer()
    return _synthesizer
