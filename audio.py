"""Audio conversion helpers for Telegram <-> OpenAI Realtime bridge.

Telegram input:    PCM16 48kHz mono
Telegram playback: PCM16 48kHz stereo
OpenAI Realtime:   PCM16 24kHz mono
"""

from __future__ import annotations

import numpy as np
import soxr

OPENAI_SAMPLE_RATE = 24_000
OPENAI_CHANNELS = 1
OPENAI_CHUNK_MS = 60
OPENAI_CHUNK_SAMPLES = OPENAI_SAMPLE_RATE * OPENAI_CHUNK_MS // 1000
OPENAI_CHUNK_BYTES = OPENAI_CHUNK_SAMPLES * 2

TELEGRAM_SAMPLE_RATE = 48_000
TELEGRAM_IN_CHANNELS = 1
TELEGRAM_OUT_CHANNELS = 2
TELEGRAM_FRAME_MS = 20
TELEGRAM_FRAME_SAMPLES = TELEGRAM_SAMPLE_RATE * TELEGRAM_FRAME_MS // 1000
TELEGRAM_FRAME_BYTES = TELEGRAM_FRAME_SAMPLES * TELEGRAM_OUT_CHANNELS * 2

_RESAMPLER_QUALITY = "HQ"


class StreamingResampler:
    def __init__(self, in_rate: int, out_rate: int, channels: int):
        self.channels = channels
        self._rs = soxr.ResampleStream(
            in_rate,
            out_rate,
            channels,
            dtype="int16",
            quality=_RESAMPLER_QUALITY,
        )

    def process(self, pcm_bytes: bytes, last: bool = False) -> bytes:
        if not pcm_bytes:
            return b""

        samples = np.frombuffer(pcm_bytes, dtype=np.int16).copy()
        if self.channels > 1:
            samples = samples.reshape(-1, self.channels)

        out = self._rs.resample_chunk(samples, last=last)

        if self.channels > 1:
            out = out.reshape(-1)

        return out.astype(np.int16, copy=False).tobytes()


_in_resampler: StreamingResampler | None = None
_out_resampler: StreamingResampler | None = None


def reset_resamplers() -> None:
    global _in_resampler, _out_resampler
    _in_resampler = StreamingResampler(48_000, 24_000, 1)
    _out_resampler = StreamingResampler(24_000, 48_000, 1)


def _ensure_resamplers() -> None:
    if _in_resampler is None or _out_resampler is None:
        reset_resamplers()


def pcm_rms(pcm_bytes: bytes) -> float:
    if not pcm_bytes:
        return 0.0
    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples))))


def gate_noise_floor(pcm_bytes: bytes, rms_threshold: float = 0.0) -> bytes:
    """Zero out only very quiet chunks while preserving timing."""
    if not pcm_bytes or rms_threshold <= 0:
        return pcm_bytes
    if pcm_rms(pcm_bytes) < rms_threshold:
        return b"\x00" * len(pcm_bytes)
    return pcm_bytes


def resample_48k_to_24k_mono(pcm_bytes: bytes) -> bytes:
    _ensure_resamplers()
    assert _in_resampler is not None
    return _in_resampler.process(pcm_bytes)


def resample_24k_to_48k_stereo(pcm_bytes: bytes) -> bytes:
    _ensure_resamplers()
    assert _out_resampler is not None

    mono_48k = _out_resampler.process(pcm_bytes)
    if not mono_48k:
        return b""

    mono = np.frombuffer(mono_48k, dtype=np.int16)
    stereo = np.empty(mono.size * 2, dtype=np.int16)
    stereo[0::2] = mono
    stereo[1::2] = mono
    return stereo.tobytes()


reset_resamplers()
