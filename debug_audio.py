from __future__ import annotations

import asyncio
import logging
import os
import wave
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Dict, Optional

import numpy as np

logger = logging.getLogger(__name__)


class WavAppendWriter:
    def __init__(self, path: Path, sample_rate: int, channels: int):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._wf = wave.open(str(path), "wb")
        self._wf.setnchannels(channels)
        self._wf.setsampwidth(2)
        self._wf.setframerate(sample_rate)
        self._lock = Lock()

    def write(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        with self._lock:
            self._wf.writeframes(pcm_bytes)
            self._wf._file.flush()  # type: ignore[attr-defined]

    def close(self) -> None:
        with self._lock:
            try:
                self._wf.close()
            except Exception:
                pass


@dataclass
class StageStats:
    bytes_total: int = 0
    chunks_total: int = 0
    sample_rate: int = 0
    channels: int = 0
    rms_sum: float = 0.0
    peak_abs_max: int = 0
    clip_samples: int = 0
    samples_total: int = 0

    def update(self, pcm_bytes: bytes, sample_rate: int, channels: int) -> None:
        self.bytes_total += len(pcm_bytes)
        self.chunks_total += 1
        self.sample_rate = sample_rate
        self.channels = channels
        if not pcm_bytes:
            return

        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.int32)
        if samples.size == 0:
            return

        abs_samples = np.abs(samples)
        self.peak_abs_max = max(self.peak_abs_max, int(abs_samples.max()))
        self.clip_samples += int((abs_samples >= 32760).sum())
        self.samples_total += int(samples.size)
        self.rms_sum += float(np.sqrt(np.mean(np.square(samples.astype(np.float32)))))

    def summary(self) -> str:
        avg_rms = self.rms_sum / self.chunks_total if self.chunks_total else 0.0
        clip_pct = (100.0 * self.clip_samples / self.samples_total) if self.samples_total else 0.0
        return (
            f"chunks={self.chunks_total} data={self.bytes_total / 1024:.1f}KiB "
            f"rate={self.sample_rate} ch={self.channels} avg_rms={avg_rms:.1f} "
            f"peak={self.peak_abs_max} clip={clip_pct:.3f}%"
        )


class AudioDiagnostics:
    def __init__(self, enabled: bool, dump_dir: Optional[str], log_interval_sec: float):
        self.enabled = enabled
        self.dump_dir = Path(dump_dir).resolve() if dump_dir else None
        self.log_interval_sec = log_interval_sec
        self._writers: Dict[str, WavAppendWriter] = {}
        self._stats: Dict[str, StageStats] = {}
        self._counters: Dict[str, int] = {
            "playback_underruns": 0,
            "input_queue_drops": 0,
            "send_frame_errors": 0,
            "send_audio_errors": 0,
        }
        self._report_task: Optional[asyncio.Task] = None

    @classmethod
    def from_env(cls) -> "AudioDiagnostics":
        enabled = os.environ.get("DEBUG_AUDIO", "1").strip().lower() in {"1", "true", "yes", "on"}
        dump_dir = os.environ.get("DEBUG_AUDIO_DUMP_DIR", "./debug_audio")
        log_interval = float(os.environ.get("DEBUG_AUDIO_LOG_INTERVAL_SEC", "3"))
        return cls(enabled=enabled, dump_dir=dump_dir, log_interval_sec=log_interval)

    def bump(self, key: str, value: int = 1) -> None:
        if self.enabled:
            self._counters[key] = self._counters.get(key, 0) + value

    def write_stage(self, stage: str, pcm_bytes: bytes, sample_rate: int, channels: int) -> None:
        if not self.enabled:
            return

        stats = self._stats.setdefault(stage, StageStats())
        stats.update(pcm_bytes, sample_rate, channels)

        if self.dump_dir is None:
            return
        writer = self._writers.get(stage)
        if writer is None:
            writer = WavAppendWriter(self.dump_dir / f"{stage}.wav", sample_rate, channels)
            self._writers[stage] = writer
        writer.write(pcm_bytes)

    async def start(self) -> None:
        if not self.enabled or self._report_task is not None:
            return
        self._report_task = asyncio.create_task(self._report_loop())
        logger.info("Audio diagnostics enabled; dump_dir=%s", self.dump_dir)

    async def stop(self) -> None:
        if self._report_task is not None:
            self._report_task.cancel()
            try:
                await self._report_task
            except asyncio.CancelledError:
                pass
            self._report_task = None

        for writer in self._writers.values():
            writer.close()
        self._writers.clear()

        if self.enabled and self._stats:
            self.log_report(final=True)

    async def _report_loop(self) -> None:
        while True:
            await asyncio.sleep(self.log_interval_sec)
            self.log_report(final=False)

    def log_report(self, final: bool = False) -> None:
        if not self.enabled:
            return
        prefix = "AUDIO FINAL" if final else "AUDIO"
        for stage, stats in sorted(self._stats.items()):
            logger.info("[%s] %s: %s", prefix, stage, stats.summary())
        logger.info(
            "[%s] counters: underruns=%s queue_drops=%s send_frame_errors=%s send_audio_errors=%s",
            prefix,
            self._counters.get("playback_underruns", 0),
            self._counters.get("input_queue_drops", 0),
            self._counters.get("send_frame_errors", 0),
            self._counters.get("send_audio_errors", 0),
        )
