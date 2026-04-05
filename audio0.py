"""Audio format conversion utilities for Telegram <-> OpenAI Realtime API bridge.

Telegram calls use PCM16 at 48kHz mono.
OpenAI Realtime API uses PCM16 at 24kHz mono.
"""

import numpy as np
from scipy.signal import resample_poly


def pcm_bytes_to_int16(pcm_bytes: bytes) -> np.ndarray:
    """Convert raw PCM16 bytes to numpy int16 array."""
    return np.frombuffer(pcm_bytes, dtype=np.int16)


def int16_to_pcm_bytes(samples: np.ndarray) -> bytes:
    """Convert numpy float/int array to raw PCM16 bytes with clipping."""
    return np.clip(samples, -32768, 32767).astype(np.int16).tobytes()


def resample_48k_to_24k(pcm_bytes: bytes) -> bytes:
    """Downsample PCM16 audio from 48kHz (Telegram) to 24kHz (OpenAI).

    Uses polyphase filtering for high quality, low latency resampling.
    Ratio: 1/2 (down by 2).
    """
    if not pcm_bytes:
        return b""
    samples = pcm_bytes_to_int16(pcm_bytes).astype(np.float32)
    resampled = resample_poly(samples, up=1, down=2)
    return int16_to_pcm_bytes(resampled)


def resample_24k_to_48k(pcm_bytes: bytes) -> bytes:
    """Upsample PCM16 audio from 24kHz (OpenAI) to 48kHz (Telegram).

    Ratio: 2/1 (up by 2).
    """
    if not pcm_bytes:
        return b""
    samples = pcm_bytes_to_int16(pcm_bytes).astype(np.float32)
    resampled = resample_poly(samples, up=2, down=1)
    return int16_to_pcm_bytes(resampled)


# Chunk sizes
# 50ms at 24kHz mono PCM16 = 1200 samples = 2400 bytes
OPENAI_CHUNK_SAMPLES = 1200
OPENAI_CHUNK_BYTES = OPENAI_CHUNK_SAMPLES * 2  # 2 bytes per int16 sample

# 20ms at 48kHz mono PCM16 = 960 samples = 1920 bytes (standard Opus frame)
TELEGRAM_FRAME_SAMPLES = 960
TELEGRAM_FRAME_BYTES = TELEGRAM_FRAME_SAMPLES * 2
